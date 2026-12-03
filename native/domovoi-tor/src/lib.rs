//! Away chat's Tor (Domovoi 1.5.0): an embedded Arti onion client with
//! restricted discovery (Tor client authorization), used as a byte pipe.
//!
//! The apps speak away chat's own protocol (the `DAC1` preface, Noise IK,
//! framed messages) themselves; this library only opens streams to the
//! house's away onion. Three calls:
//!
//! * [`start`]: build a Tor client with state and cache directories (kept
//!   between sessions) and the folder holding the phone's client-auth key,
//!   `<onion56>.auth_private` (`<onion56>:descriptor:x25519:<base32 key>`,
//!   C Tor's format, read through Arti's stable C-Tor client keystore), and
//!   bootstrap it. One client per chat-screen session.
//! * [`open`]: connect to `onion:port` and return one end of a Unix socket
//!   pair; a task copies bytes between the other end and the Tor stream
//!   until either side closes.
//! * [`stop`]: drop the client and its runtime.
//!
//! The C ABI (`dtor_*`) is the iPhone app's; the JNI functions
//! (`Java_com_domovoi_app_away_ArtiTor_*`) are the Android app's. Nothing
//! here logs what passes through it.
//!
//! Since 1.6.0 the library also holds away chat's ML-KEM-768 and the hybrid
//! combiner for the `DAC2` handshake ([`pq`]: `dtor_pq_*`, and
//! `Java_com_domovoi_app_away_HybridKem_*`), so both apps share one
//! implementation and the ML-KEM private key never leaves Rust.
//!
//! ## Start, stop and open from several threads
//!
//! The apps may call these from any thread, in any order: a chat screen that
//! goes to the background and comes back calls stop() and then start() while
//! the first start() may still be bootstrapping (up to two minutes). So:
//!
//! * Every start() and stop() moves a generation counter on. A start()
//!   installs its client only if the counter is still where it left it;
//!   otherwise a later stop() or start() came in while it bootstrapped, and
//!   it throws its client away and returns [`ERR_STOPPED`].
//! * stop() and a later start() also cancel a bootstrap in progress, so it
//!   ends at once rather than after two minutes.
//! * Only one start() bootstraps at a time (the state and cache folders are
//!   one client's), and a start() that was cancelled has shut its runtime
//!   down before the next one begins.
//! * stop() cancels the connects of any open() in progress (they return
//!   [`ERR_STOPPED`]) and waits briefly for them to let go of the client, so
//!   the runtime, and every stream on it, has ended when stop() returns.

use std::future::Future;
use std::io;
use std::os::fd::{AsRawFd, IntoRawFd, RawFd};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;
use std::pin::{pin, Pin};
use std::str::FromStr;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::task::{ready, Context, Poll};
use std::time::{Duration, Instant};

use arti_client::config::{BoolOrAuto, TorClientConfigBuilder};
use arti_client::{StreamPrefs, TorClient};
use arti_client::{ErrorKind, HasKind};
use tokio::io::{AsyncRead, AsyncWrite, Interest, ReadBuf};
use tokio::sync::Notify;
use tor_keymgr::config::CTorClientKeystoreConfigBuilder;
use tor_keymgr::KeystoreId;

pub mod pq;

/// Results as the apps read them: `>= 0` is a file descriptor (or "ok").
pub const OK: i32 = 0;
/// Something else failed (see [`last_error`]).
pub const ERR_FAILED: i32 = -1;
/// [`open`] before [`start`], or after [`stop`].
pub const ERR_NOT_STARTED: i32 = -2;
/// The onion service's descriptor wasn't found (down, or not yet published).
pub const ERR_NOT_FOUND: i32 = -3;
/// The onion asks for a client-auth key this phone doesn't hold, or holds a wrong one.
pub const ERR_CLIENT_AUTH: i32 = -4;
/// Bootstrap or the connection took too long.
pub const ERR_TIMEOUT: i32 = -5;
/// A panic inside Tor (caught).
pub const ERR_PANIC: i32 = -6;
/// Not a failure of Tor: [`stop`] (or a newer [`start`]) came in while this
/// [`start`] bootstrapped or this [`open`] connected, so it ended without a
/// client or a stream, as asked. The caller shouldn't show it as an error.
pub const ERR_STOPPED: i32 = -7;

const BOOTSTRAP_TIMEOUT: Duration = Duration::from_secs(120);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(120);
/// How long [`stop`] waits for opens in progress to let go of the client.
const RETIRE_WAIT: Duration = Duration::from_secs(5);
const RUNTIME_SHUTDOWN: Duration = Duration::from_secs(2);

type Client = TorClient<tor_rtcompat::PreferredRuntime>;

/// A one-way "stop now" signal: set once, seen by every waiter, before or
/// after it starts waiting.
#[derive(Default)]
struct Cancel {
    set: AtomicBool,
    notify: Notify,
}

impl Cancel {
    fn cancel(&self) {
        self.set.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    fn is_cancelled(&self) -> bool {
        self.set.load(Ordering::SeqCst)
    }

    async fn cancelled(&self) {
        loop {
            let mut n = pin!(self.notify.notified());
            // Registered before the flag is read, so a cancel() between the
            // two isn't missed.
            n.as_mut().enable();
            if self.is_cancelled() {
                return;
            }
            n.await;
        }
    }
}

/// `work`'s result, or None if `cancel` fires first (`work` is then dropped,
/// which ends it). Polls `work` first, so a result already there wins.
async fn unless_cancelled<T>(work: impl Future<Output = T>, cancel: &Cancel) -> Option<T> {
    let mut work = pin!(work);
    let mut cancelled = pin!(cancel.cancelled());
    std::future::poll_fn(|cx| {
        if let Poll::Ready(v) = work.as_mut().poll(cx) {
            return Poll::Ready(Some(v));
        }
        if cancelled.as_mut().poll(cx).is_ready() {
            return Poll::Ready(None);
        }
        Poll::Pending
    })
    .await
}

/// A bootstrapped client and the runtime it runs on. Dropping it ends both
/// (and every stream [`open`] made on it).
struct Session {
    rt: Option<tokio::runtime::Runtime>,
    client: Option<Arc<Client>>,
    /// Set by [`stop`]: opens in progress give up at once.
    stopping: Cancel,
}

impl Drop for Session {
    fn drop(&mut self) {
        drop(self.client.take());
        if let Some(rt) = self.rt.take() {
            rt.shutdown_timeout(RUNTIME_SHUTDOWN);
        }
    }
}

struct Shared {
    /// Moved on by every start() and stop() (see the module's notes).
    generation: u64,
    session: Option<Arc<Session>>,
    /// The cancel signal of the latest start(), while it hasn't finished.
    starting: Option<Arc<Cancel>>,
}

static SHARED: Mutex<Shared> = Mutex::new(Shared { generation: 0, session: None, starting: None });
/// Held by the one start() that is bootstrapping.
static STARTS: Mutex<()> = Mutex::new(());
static LAST_ERROR: Mutex<String> = Mutex::new(String::new());

/// A lock that a caught panic can't leave unusable for the rest of the
/// app's life: the state behind it is consistent between statements.
fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn set_error(e: impl std::fmt::Display) {
    *lock(&LAST_ERROR) = e.to_string();
}

/// The last failure, in Arti's words (no keys, no traffic).
pub fn last_error() -> String {
    lock(&LAST_ERROR).clone()
}

fn config(state: &Path, cache: &Path, auth: &Path, trusted_prefix: Option<&Path>) -> Result<arti_client::TorClientConfig, String> {
    let mut b = TorClientConfigBuilder::from_directories(state, cache);
    let mut ks = CTorClientKeystoreConfigBuilder::default();
    ks.id(KeystoreId::from_str("domovoi-away").map_err(|e| e.to_string())?);
    ks.path(auth.to_path_buf());
    b.storage().keystore().ctor().clients().access().push(ks);
    if let Some(p) = trusted_prefix {
        // Arti checks that no one else can write to its folders, up the
        // whole path. On Android the app's own folder is the app's alone
        // (0700, its own uid), but the system's folders above it
        // (/data/user/0, 0771, the system group) fail that check, so the
        // check stops at the app's folder: everything under it is still
        // checked. Not dangerously_trust_everyone().
        b.storage().permissions().ignore_prefix(p.to_path_buf());
    }
    b.build().map_err(|e| e.to_string())
}

/// Start a Tor client and bootstrap it (blocking, up to two minutes).
/// A client already running is stopped first, and a start() still
/// bootstrapping is cancelled (it returns [`ERR_STOPPED`]).
///
/// Returns [`OK`], [`ERR_STOPPED`] when a [`stop`] or a newer start() came
/// in meanwhile, [`ERR_TIMEOUT`], or [`ERR_FAILED`].
pub fn start(state: &Path, cache: &Path, auth: &Path, trusted_prefix: Option<&Path>) -> i32 {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let cfg = config(state, cache, auth, trusted_prefix);
    start_with(move || async move {
        let cfg = cfg.map_err(|e| (ERR_FAILED, e))?;
        match tokio::time::timeout(BOOTSTRAP_TIMEOUT, TorClient::create_bootstrapped(cfg)).await {
            Ok(Ok(client)) => Ok(client),
            Ok(Err(e)) => Err((ERR_FAILED, e.to_string())),
            Err(_) => Err((ERR_TIMEOUT, "Tor didn't bootstrap in time".to_string())),
        }
    })
}

/// [`start`] with the bootstrap given: what the tests drive without a
/// network. `bootstrap` runs on the new client's runtime.
fn start_with<B, F>(bootstrap: B) -> i32
where
    B: FnOnce() -> F,
    F: Future<Output = Result<Arc<Client>, (i32, String)>>,
{
    ignore_sigpipe_on_android();
    let me = Arc::new(Cancel::default());
    let (generation, old, superseded) = {
        let mut s = lock(&SHARED);
        s.generation += 1;
        (s.generation, s.session.take(), s.starting.replace(me.clone()))
    };
    if let Some(c) = superseded {
        c.cancel();
    }
    if let Some(s) = old {
        retire(s);
    }
    let result = {
        let _one = lock(&STARTS);
        bootstrap_and_install(generation, &me, bootstrap)
    };
    let mut s = lock(&SHARED);
    if s.starting.as_ref().is_some_and(|c| Arc::ptr_eq(c, &me)) {
        s.starting = None;
    }
    result
}

fn bootstrap_and_install<B, F>(generation: u64, me: &Cancel, bootstrap: B) -> i32
where
    B: FnOnce() -> F,
    F: Future<Output = Result<Arc<Client>, (i32, String)>>,
{
    let stopped = || {
        set_error("Tor was stopped while it started");
        ERR_STOPPED
    };
    if me.is_cancelled() {
        return stopped();
    }
    let rt = match tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build() {
        Ok(rt) => rt,
        Err(e) => {
            set_error(e);
            return ERR_FAILED;
        }
    };
    let made = rt.block_on(unless_cancelled(bootstrap(), me));
    let client = match made {
        Some(Ok(client)) => client,
        Some(Err((code, e))) => {
            rt.shutdown_timeout(RUNTIME_SHUTDOWN);
            set_error(e);
            return code;
        }
        None => {
            rt.shutdown_timeout(RUNTIME_SHUTDOWN);
            return stopped();
        }
    };
    let session = Arc::new(Session { rt: Some(rt), client: Some(client), stopping: Cancel::default() });
    {
        let mut s = lock(&SHARED);
        if s.generation == generation && !me.is_cancelled() {
            s.session = Some(session);
            return OK;
        }
    }
    // A stop() or a newer start() came in after the bootstrap finished: this
    // client is no one's (dropped here, outside the lock).
    drop(session);
    stopped()
}

/// End a session: opens in progress hold a clone and give up at once on
/// `stopping`; wait (briefly) for them, so the runtime ends here.
fn retire(s: Arc<Session>) {
    s.stopping.cancel();
    let deadline = Instant::now() + RETIRE_WAIT;
    let mut s = s;
    loop {
        match Arc::try_unwrap(s) {
            Ok(session) => return drop(session),
            // Whoever lets go last ends it.
            Err(_) if Instant::now() >= deadline => return,
            Err(still) => {
                s = still;
                std::thread::sleep(Duration::from_millis(5));
            }
        }
    }
}

fn kind_code(kind: ErrorKind) -> i32 {
    match kind {
        ErrorKind::OnionServiceNotFound | ErrorKind::OnionServiceNotRunning => ERR_NOT_FOUND,
        ErrorKind::OnionServiceMissingClientAuth | ErrorKind::OnionServiceWrongClientAuth => ERR_CLIENT_AUTH,
        _ => ERR_FAILED,
    }
}

/// Open one stream to `onion:port`; returns a file descriptor (one end of
/// a Unix socket pair) the caller owns, or a negative `ERR_*`
/// ([`ERR_STOPPED`] when [`stop`] came in while it connected).
pub fn open(onion: &str, port: u16) -> i32 {
    let onion = onion.to_string();
    open_with(move |client| async move {
        let mut prefs = StreamPrefs::new();
        prefs.connect_to_onion_services(BoolOrAuto::Explicit(true));
        match tokio::time::timeout(CONNECT_TIMEOUT, client.connect_with_prefs((onion.as_str(), port), &prefs)).await {
            Ok(Ok(stream)) => Ok(stream),
            Ok(Err(e)) => Err((kind_code(e.kind()), e.to_string())),
            Err(_) => Err((ERR_TIMEOUT, "the onion didn't answer in time".to_string())),
        }
    })
}

/// [`open`] with the connect given: what the tests drive without a network.
fn open_with<C, F, S>(connect: C) -> i32
where
    C: FnOnce(Arc<Client>) -> F,
    F: Future<Output = Result<S, (i32, String)>>,
    S: AsyncRead + AsyncWrite + Unpin + Send + 'static,
{
    let Some(session) = lock(&SHARED).session.clone() else { return ERR_NOT_STARTED };
    let (Some(client), Some(rt)) = (session.client.clone(), session.rt.as_ref()) else { return ERR_NOT_STARTED };
    let handle = rt.handle().clone();
    let connected = handle.block_on(unless_cancelled(connect(client), &session.stopping));
    let stream = match connected {
        Some(Ok(stream)) => stream,
        Some(Err((code, e))) => {
            set_error(e);
            return code;
        }
        None => {
            set_error("Tor was stopped while the stream opened");
            return ERR_STOPPED;
        }
    };
    if session.stopping.is_cancelled() {
        set_error("Tor was stopped while the stream opened");
        return ERR_STOPPED;
    }
    match pipe_to_app(&handle, stream) {
        Ok((fd, _copy)) => fd,
        Err(e) => {
            set_error(e);
            ERR_FAILED
        }
    }
}

// ── The socket pair, and SIGPIPE ──────────────────────────────────────────
//
// Writing to a socket whose other end is closed raises SIGPIPE, and its
// default action ends the process. A Rust program ignores SIGPIPE before
// main(), but this is a library inside an app (a JNI library on Android, a
// static library on the iPhone), where Rust's start-up never ran. If the
// app closed its end mid-stream while Tor data was still arriving, the copy
// task's next write would end the app; and if the stream ended (stop(), or
// the house closed it) while the app was still writing its end, the app's
// own write would. So:
//
// * Apple: SO_NOSIGPIPE on both ends of the pair: every write to either end
//   fails with EPIPE instead, ours and the app's (iOS apps don't ignore
//   SIGPIPE; FileHandle and write(2) would raise it). Without it, a write to
//   std's UnixStream::pair() does raise SIGPIPE on Apple (the tests show it).
// * Linux (Android): there is no SO_NOSIGPIPE. Our end is written with
//   send(MSG_NOSIGNAL) (`AppEnd`; today's std happens to do the same for its
//   Unix streams, but the crate doesn't rely on that). The app writes its end
//   with FileOutputStream, a plain write(2), and Android leaves SIGPIPE at its
//   default action in app processes (measured on an Android 14 emulator:
//   /proc/<app>/status SigIgn is 0x1, SIGHUP only). So start() sets SIGPIPE
//   to ignored there, unless the app has its own handler or setting
//   (`ignore_sigpipe_on_android`): the app's write then fails with EPIPE, an
//   IOException the app already treats as a dropped connection. It is
//   process-wide, which is why it is Android only and only from the default.
//
// Arti's own sockets to Tor relays are TCP streams, which Rust's standard
// library (and mio, under tokio) write with MSG_NOSIGNAL on Linux and open
// with SO_NOSIGPIPE on Apple.

/// Android only (see above): SIGPIPE from its default action to ignored, so
/// the app's own writes to a closed stream fail with EPIPE. Left alone when
/// the app set anything else.
fn ignore_sigpipe_on_android() {
    #[cfg(target_os = "android")]
    // SAFETY: reading SIGPIPE's action, and replacing the default one.
    unsafe {
        let mut old: libc::sigaction = std::mem::zeroed();
        if libc::sigaction(libc::SIGPIPE, std::ptr::null(), &mut old) == 0 && old.sa_sigaction == libc::SIG_DFL {
            libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        }
    }
}

#[cfg(any(target_os = "linux", target_os = "android"))]
const SEND_FLAGS: libc::c_int = libc::MSG_NOSIGNAL;
#[cfg(not(any(target_os = "linux", target_os = "android")))]
const SEND_FLAGS: libc::c_int = 0;

#[cfg(target_vendor = "apple")]
fn no_sigpipe(sock: &impl AsRawFd) -> io::Result<()> {
    let one: libc::c_int = 1;
    // SAFETY: a valid socket, and a pointer to an int of the size given.
    let r = unsafe {
        libc::setsockopt(
            sock.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_NOSIGPIPE,
            (&one as *const libc::c_int).cast(),
            std::mem::size_of::<libc::c_int>() as libc::socklen_t,
        )
    };
    if r == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

#[cfg(not(target_vendor = "apple"))]
fn no_sigpipe(_sock: &impl AsRawFd) -> io::Result<()> {
    Ok(())
}

/// Our end of the pair: reads as a tokio UnixStream, writes with
/// send(SEND_FLAGS), so a write after the app closed its end is an EPIPE
/// error, never a signal.
struct AppEnd(tokio::net::UnixStream);

impl AsyncRead for AppEnd {
    fn poll_read(self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.get_mut().0).poll_read(cx, buf)
    }
}

impl AsyncWrite for AppEnd {
    fn poll_write(self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[u8]) -> Poll<io::Result<usize>> {
        let s = &self.get_mut().0;
        loop {
            ready!(s.poll_write_ready(cx))?;
            let sent = s.try_io(Interest::WRITABLE, || {
                // SAFETY: a valid socket and buffer, for the length given.
                let n = unsafe { libc::send(s.as_raw_fd(), buf.as_ptr().cast(), buf.len(), SEND_FLAGS) };
                if n < 0 {
                    Err(io::Error::last_os_error())
                } else {
                    Ok(n as usize)
                }
            });
            match sent {
                // try_io cleared the readiness: wait for the next.
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
                r => return Poll::Ready(r),
            }
        }
    }

    fn poll_flush(self: Pin<&mut Self>, _cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Poll::Ready(Ok(()))
    }

    fn poll_shutdown(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.get_mut().0).poll_shutdown(cx)
    }
}

/// A Unix socket pair: a task on `handle` copies between one end and
/// `stream` until either side closes; the other end's descriptor is the
/// caller's (with the task, which the tests wait on).
fn pipe_to_app<S>(handle: &tokio::runtime::Handle, mut stream: S) -> io::Result<(RawFd, tokio::task::JoinHandle<()>)>
where
    S: AsyncRead + AsyncWrite + Unpin + Send + 'static,
{
    let (ours, theirs) = std::os::unix::net::UnixStream::pair()?;
    no_sigpipe(&ours)?;
    no_sigpipe(&theirs)?;
    ours.set_nonblocking(true)?;
    let copy = handle.spawn(async move {
        if let Ok(local) = tokio::net::UnixStream::from_std(ours) {
            let _ = tokio::io::copy_bidirectional(&mut AppEnd(local), &mut stream).await;
        }
    });
    Ok((theirs.into_raw_fd(), copy))
}

/// Drop the client and its runtime (open streams end), and cancel a start()
/// still bootstrapping (it returns [`ERR_STOPPED`]). Harmless when none runs.
pub fn stop() {
    let (old, starting) = {
        let mut s = lock(&SHARED);
        s.generation += 1;
        (s.session.take(), s.starting.take())
    };
    if let Some(c) = starting {
        c.cancel();
    }
    if let Some(s) = old {
        retire(s);
    }
}

fn guarded(f: impl FnOnce() -> i32) -> i32 {
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(v) => v,
        Err(_) => {
            set_error("panic in Tor");
            ERR_PANIC
        }
    }
}

// ── C ABI (the iPhone app) ────────────────────────────────────────────────

unsafe fn c_str<'a>(p: *const std::ffi::c_char) -> Option<&'a str> {
    if p.is_null() {
        None
    } else {
        std::ffi::CStr::from_ptr(p).to_str().ok()
    }
}

/// `trusted_prefix` may be null.
///
/// # Safety
/// Each pointer is null or a NUL-terminated UTF-8 string.
#[no_mangle]
pub unsafe extern "C" fn dtor_start(
    state: *const std::ffi::c_char,
    cache: *const std::ffi::c_char,
    auth: *const std::ffi::c_char,
    trusted_prefix: *const std::ffi::c_char,
) -> i32 {
    guarded(|| match (c_str(state), c_str(cache), c_str(auth)) {
        (Some(s), Some(c), Some(a)) => start(Path::new(s), Path::new(c), Path::new(a), c_str(trusted_prefix).map(Path::new)),
        _ => ERR_FAILED,
    })
}

/// # Safety
/// `onion` is a NUL-terminated UTF-8 string.
#[no_mangle]
pub unsafe extern "C" fn dtor_open(onion: *const std::ffi::c_char, port: u16) -> i32 {
    guarded(|| match c_str(onion) {
        Some(o) => open(o, port),
        None => ERR_FAILED,
    })
}

#[no_mangle]
pub extern "C" fn dtor_stop() {
    let _ = guarded(|| {
        stop();
        OK
    });
}

// ── JNI (the Android app: com.domovoi.app.away.ArtiTor) ───────────────────

#[cfg(target_os = "android")]
mod android {
    use super::*;
    use jni::objects::{JClass, JString};
    use jni::sys::{jint, jstring};
    use jni::JNIEnv;

    fn string(env: &mut JNIEnv, s: &JString) -> Option<String> {
        if s.is_null() {
            return None;
        }
        env.get_string(s).ok().map(|j| j.into())
    }

    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_ArtiTor_nativeStart(
        mut env: JNIEnv,
        _class: JClass,
        state: JString,
        cache: JString,
        auth: JString,
        trusted_prefix: JString,
    ) -> jint {
        let (s, c, a, p) = (string(&mut env, &state), string(&mut env, &cache), string(&mut env, &auth), string(&mut env, &trusted_prefix));
        guarded(|| match (s, c, a) {
            (Some(s), Some(c), Some(a)) => start(Path::new(&s), Path::new(&c), Path::new(&a), p.as_deref().map(Path::new)),
            _ => ERR_FAILED,
        })
    }

    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_ArtiTor_nativeOpen(mut env: JNIEnv, _class: JClass, onion: JString, port: jint) -> jint {
        let o = string(&mut env, &onion);
        guarded(|| match (o, u16::try_from(port)) {
            (Some(o), Ok(p)) => open(&o, p),
            _ => ERR_FAILED,
        })
    }

    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_ArtiTor_nativeStop(_env: JNIEnv, _class: JClass) {
        let _ = guarded(|| {
            stop();
            OK
        });
    }

    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_ArtiTor_nativeLastError(env: JNIEnv, _class: JClass) -> jstring {
        env.new_string(last_error()).map(|s| s.into_raw()).unwrap_or(std::ptr::null_mut())
    }
}

#[cfg(test)]
mod tests;

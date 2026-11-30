//! The crate's own tests: start/stop/open from several threads (no network:
//! the bootstrap and the connect are stand-ins, the client a real but
//! unbootstrapped one), and SIGPIPE on the socket pair (in a child process,
//! with SIGPIPE's default action, as an app has it).

use super::*;
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::net::UnixStream;
use std::os::unix::process::ExitStatusExt;
use std::sync::atomic::AtomicUsize;
use std::sync::mpsc;
use std::thread;

use tokio::io::{AsyncReadExt, AsyncWriteExt, DuplexStream};

type Made = Result<Arc<Client>, (i32, String)>;
type Opened = Result<DuplexStream, (i32, String)>;

/// The tests share the crate's one session, so they run one at a time.
static SERIAL: Mutex<()> = Mutex::new(());

fn serial() -> MutexGuard<'static, ()> {
    let g = lock(&SERIAL);
    stop();
    g
}

/// A real client, never bootstrapped (BootstrapBehavior::Manual: it opens
/// no connection), in folders of its own. Called on the session's runtime.
fn fake_client() -> Arc<Client> {
    static N: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().join(format!("domovoi-tor-test-{}-{}", std::process::id(), N.fetch_add(1, Ordering::SeqCst)));
    let mut b = TorClientConfigBuilder::from_directories(dir.join("state"), dir.join("cache"));
    // Test folders under the system's temp folder, which Arti's checks
    // (rightly) refuse for real use.
    b.storage().permissions().dangerously_trust_everyone();
    TorClient::builder()
        .config(b.build().unwrap())
        .bootstrap_behavior(arti_client::BootstrapBehavior::Manual)
        .create_unbootstrapped()
        .unwrap()
}

fn running() -> bool {
    lock(&SHARED).session.is_some()
}

fn start_now() -> i32 {
    start_with(|| async { Ok(fake_client()) })
}

/// A start() whose bootstrap never ends by itself, on its own thread;
/// returns once the bootstrap has begun.
fn start_hanging() -> thread::JoinHandle<i32> {
    let (began, rx) = mpsc::channel();
    let t = thread::spawn(move || {
        start_with(move || async move {
            began.send(()).unwrap();
            std::future::pending::<Made>().await
        })
    });
    rx.recv_timeout(Duration::from_secs(30)).expect("the bootstrap began");
    t
}

fn open_fake(stream: DuplexStream) -> i32 {
    open_with(move |_client| async move { Ok::<_, (i32, String)>(stream) })
}

#[test]
fn stop_during_the_bootstrap_cancels_it() {
    let _s = serial();
    let starting = start_hanging();
    let at = Instant::now();
    stop();
    assert_eq!(starting.join().unwrap(), ERR_STOPPED);
    assert!(at.elapsed() < Duration::from_secs(5), "{:?}", at.elapsed());
    assert!(!running());
    assert_eq!(open_fake(tokio::io::duplex(64).0), ERR_NOT_STARTED);
    assert!(last_error().contains("stopped"), "{}", last_error());
}

/// The bootstrap finished, but stop() came in before start() installed the
/// client: the generation check throws it away.
#[test]
fn stop_after_the_bootstrap_but_before_start_returns_wins() {
    let _s = serial();
    let code = start_with(|| async {
        let client = fake_client();
        stop();
        Ok(client)
    });
    assert_eq!(code, ERR_STOPPED);
    assert!(!running());
}

#[test]
fn a_second_start_cancels_the_first_and_runs() {
    let _s = serial();
    let first = start_hanging();
    assert_eq!(start_now(), OK);
    assert_eq!(first.join().unwrap(), ERR_STOPPED);
    assert!(running(), "the first start's ending must not undo the second");
    stop();
    assert!(!running());
}

#[test]
fn start_stop_start_runs_and_a_failed_bootstrap_says_why() {
    let _s = serial();
    assert_eq!(start_now(), OK);
    stop();
    assert_eq!(start_now(), OK);
    assert!(running());
    // A start() stops the client already running first.
    assert_eq!(start_with(|| async { Made::Err((ERR_TIMEOUT, "slow".into())) }), ERR_TIMEOUT);
    assert_eq!(last_error(), "slow");
    assert!(!running());
    stop();
    stop();
}

#[test]
fn open_before_start_and_after_stop_is_not_started() {
    let _s = serial();
    assert_eq!(open_fake(tokio::io::duplex(64).0), ERR_NOT_STARTED);
    assert_eq!(start_now(), OK);
    stop();
    assert_eq!(open_fake(tokio::io::duplex(64).0), ERR_NOT_STARTED);
}

#[test]
fn stop_cancels_an_open_in_progress() {
    let _s = serial();
    assert_eq!(start_now(), OK);
    let (began, rx) = mpsc::channel();
    let opening = thread::spawn(move || {
        open_with(move |_client| async move {
            began.send(()).unwrap();
            std::future::pending::<Opened>().await
        })
    });
    rx.recv_timeout(Duration::from_secs(30)).unwrap();
    let at = Instant::now();
    stop();
    assert_eq!(opening.join().unwrap(), ERR_STOPPED);
    assert!(at.elapsed() < Duration::from_secs(5), "{:?}", at.elapsed());
    assert!(!running());
}

#[test]
fn an_open_stream_carries_bytes_both_ways_and_ends_on_stop() {
    let _s = serial();
    assert_eq!(start_now(), OK);
    let (tor_side, mut far) = tokio::io::duplex(4096);
    let fd = open_fake(tor_side);
    assert!(fd >= 0, "{fd}: {}", last_error());
    // SAFETY: the descriptor open() just handed over, owned from here on.
    let mut app = unsafe { UnixStream::from_raw_fd(fd) };
    app.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap();

    rt.block_on(far.write_all(b"from tor")).unwrap();
    let mut got = [0u8; 8];
    app.read_exact(&mut got).unwrap();
    assert_eq!(&got, b"from tor");
    app.write_all(b"from app").unwrap();
    let mut got = [0u8; 8];
    rt.block_on(far.read_exact(&mut got)).unwrap();
    assert_eq!(&got, b"from app");

    stop();
    let mut rest = Vec::new();
    assert_eq!(app.read_to_end(&mut rest).unwrap(), 0, "the stream ends with the client");
}

#[test]
fn a_cancel_before_the_wait_is_not_lost() {
    let c = Cancel::default();
    c.cancel();
    let rt = tokio::runtime::Builder::new_current_thread().build().unwrap();
    rt.block_on(c.cancelled());
    assert_eq!(rt.block_on(unless_cancelled(std::future::pending::<()>(), &c)), None);
    assert_eq!(rt.block_on(unless_cancelled(async { 7 }, &c)), Some(7), "a result already there wins");
}

// ── SIGPIPE (B2) ──────────────────────────────────────────────────────────
//
// Rust's test harness ignores SIGPIPE before main(), as every Rust program
// does; an app linking this library doesn't. So each case runs this test
// binary again, as a child, with SIGPIPE put back to its default action
// (which ends the process): the child exits cleanly only if no SIGPIPE was
// raised.

const CHILD: &str = "DOMOVOI_TOR_SIGPIPE_CHILD";

fn run_child(test: &str) -> std::process::ExitStatus {
    std::process::Command::new(std::env::current_exe().unwrap())
        .args(["--exact", test, "--ignored", "--nocapture", "--test-threads=1"])
        .env(CHILD, "1")
        .status()
        .unwrap()
}

/// In a child: SIGPIPE's default action, as in an app. False when not a child.
fn as_an_app() -> bool {
    if std::env::var_os(CHILD).is_none() {
        return false;
    }
    // SAFETY: setting a signal's disposition to its default.
    unsafe { libc::signal(libc::SIGPIPE, libc::SIG_DFL) };
    true
}

/// macOS delivers a socket's SIGPIPE to the process, not the writing
/// thread, so it may land a moment after the write returned: a child waits
/// a little before it says it lived.
fn settle() {
    thread::sleep(Duration::from_millis(200));
}

/// The harness works: an unprotected write to a closed socket does end the
/// child with SIGPIPE, so the cases below would see one.
#[test]
fn a_child_sees_a_sigpipe() {
    let status = run_child("tests::child_unprotected_write");
    assert_eq!(status.signal(), Some(libc::SIGPIPE), "{status:?}");
}

#[test]
fn the_app_closing_its_end_mid_stream_does_not_kill_the_process() {
    let status = run_child("tests::child_app_closes_mid_stream");
    assert!(status.success(), "{status:?}, signal {:?}", status.signal());
}

#[test]
fn the_app_writing_after_stop_gets_an_error_not_a_signal() {
    let status = run_child("tests::child_app_writes_after_the_copy_ended");
    assert!(status.success(), "{status:?}, signal {:?}", status.signal());
}

#[test]
#[ignore = "a child of a_child_sees_a_sigpipe"]
fn child_unprotected_write() {
    if !as_an_app() {
        return;
    }
    let mut fds = [0 as libc::c_int; 2];
    // SAFETY: a plain socket pair, one end closed, one byte written to the other.
    unsafe {
        assert_eq!(libc::socketpair(libc::AF_UNIX, libc::SOCK_STREAM, 0, fds.as_mut_ptr()), 0);
        libc::close(fds[1]);
        libc::write(fds[0], b"x".as_ptr().cast(), 1);
    }
    settle();
    println!("no SIGPIPE");
}

#[test]
#[ignore = "a child of the_app_closing_its_end_mid_stream_does_not_kill_the_process"]
fn child_app_closes_mid_stream() {
    if !as_an_app() {
        return;
    }
    let rt = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().unwrap();
    let (tor_side, mut far) = tokio::io::duplex(64 * 1024);
    // Tor's side keeps sending, as a busy stream does.
    rt.spawn(async move {
        let chunk = [0x5a_u8; 16 * 1024];
        while far.write_all(&chunk).await.is_ok() {}
    });
    let (fd, copy) = pipe_to_app(rt.handle(), tor_side).unwrap();
    // SAFETY: the app's end, owned from here on.
    let mut app = unsafe { UnixStream::from_raw_fd(fd) };
    let mut some = [0u8; 4096];
    app.read_exact(&mut some).unwrap();
    // The app closes its end with data still on the way.
    drop(app);
    rt.block_on(async { tokio::time::timeout(Duration::from_secs(10), copy).await })
        .expect("the copy ended")
        .unwrap();
    settle();
    println!("survived");
}

#[test]
#[ignore = "a child of the_app_writing_after_stop_gets_an_error_not_a_signal"]
fn child_app_writes_after_the_copy_ended() {
    if !as_an_app() {
        return;
    }
    let rt = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().unwrap();
    let (tor_side, _far) = tokio::io::duplex(1024);
    let (fd, _copy) = pipe_to_app(rt.handle(), tor_side).unwrap();
    // SAFETY: the app's end, owned from here on.
    let mut app = unsafe { UnixStream::from_raw_fd(fd) };
    // As stop() does: the runtime ends, and our end with it.
    rt.shutdown_timeout(Duration::from_secs(2));
    let mut rest = Vec::new();
    assert_eq!(app.read_to_end(&mut rest).unwrap(), 0);
    // The app writes its end with a plain write(2), as FileHandle and
    // FileOutputStream do (std's UnixStream would use send(MSG_NOSIGNAL) on
    // Linux, which proves nothing). Apple: SO_NOSIGPIPE on the app's end.
    // Android: start() ignores SIGPIPE (left at its default in app processes).
    if cfg!(any(target_vendor = "apple", target_os = "android")) {
        ignore_sigpipe_on_android();
        // SAFETY: the app's descriptor, still open, and a valid buffer.
        let n = unsafe { libc::write(app.as_raw_fd(), b"too late".as_ptr().cast(), 8) };
        let err = io::Error::last_os_error();
        assert_eq!(n, -1);
        assert_eq!(err.raw_os_error(), Some(libc::EPIPE), "{err}");
    }
    settle();
    println!("survived");
}

/// The C header's codes are the crate's (the iPhone app reads the header).
#[test]
fn the_header_says_the_same_codes() {
    let header = include_str!("../include/domovoi_tor.h");
    for (name, value) in [
        ("DTOR_OK", OK),
        ("DTOR_ERR_FAILED", ERR_FAILED),
        ("DTOR_ERR_NOT_STARTED", ERR_NOT_STARTED),
        ("DTOR_ERR_NOT_FOUND", ERR_NOT_FOUND),
        ("DTOR_ERR_CLIENT_AUTH", ERR_CLIENT_AUTH),
        ("DTOR_ERR_TIMEOUT", ERR_TIMEOUT),
        ("DTOR_ERR_PANIC", ERR_PANIC),
        ("DTOR_ERR_STOPPED", ERR_STOPPED),
    ] {
        let want = if value < 0 { format!("#define {name} ({value})") } else { format!("#define {name} {value}") };
        assert!(header.contains(&want), "{want}");
    }
}

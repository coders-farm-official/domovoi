//! Away chat's hybrid handshake (`DAC2`, Domovoi 1.6.0): ML-KEM-768 (FIPS 203
//! final, Cryspen's libcrux-ml-kem) and the hybrid combiner, for both apps.
//! design-notes PQ-HYBRID.md, sections 2.2 and 6.2.
//!
//! The phone is always the caller: it makes a fresh ML-KEM key pair per
//! connection ([`keygen`]), sends the encapsulation key `ek` in Noise message
//! 1, and decapsulates the house's ciphertext `ct` from message 2
//! ([`decapsulate`]). Then [`combine`] mixes the KEM secret into the keys
//! Noise's `Split()` would have made.
//!
//! **The private key never leaves this library.** [`keygen`] keeps it here
//! and hands out an opaque handle (a number, never a pointer, so a stale or
//! repeated handle is an error code, not memory corruption). [`decapsulate`]
//! consumes the handle: one use only, whatever the outcome. [`free`] drops a
//! handle for a connection that ended early. The key is wiped (zeroize) when
//! its handle goes. Kotlin and Swift only ever hold the handle, `ek`, `ct`
//! and the shared secret, and zero the buffers they hold.
//!
//! [`validate_ek`] and [`encapsulate`] (with explicit randomness) are the
//! answerer's side, which no phone runs: they are here for the tests, the
//! vectors and an app's loopback house. [`encapsulate`] always runs FIPS 203's
//! encapsulation-key check first and refuses a key that fails it.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;

use hkdf::Hkdf;
use libcrux_ml_kem::mlkem768::{self, MlKem768Ciphertext, MlKem768PrivateKey, MlKem768PublicKey};
use sha2::{Digest, Sha256};
use zeroize::{Zeroize, Zeroizing};

use super::{lock, ERR_FAILED};

/// ML-KEM-768 encapsulation key (public), bytes.
pub const EK_LEN: usize = 1184;
/// ML-KEM-768 ciphertext, bytes.
pub const CT_LEN: usize = 1088;
/// ML-KEM shared secret, bytes.
pub const SS_LEN: usize = 32;
/// ML-KEM-768 decapsulation key (private), bytes. Never leaves this module.
pub const DK_LEN: usize = 2400;
/// Key generation seed: FIPS 203's `d || z`.
pub const SEED_LEN: usize = 64;
/// Encapsulation randomness: FIPS 203's `m`.
pub const RAND_LEN: usize = 32;
/// Noise's chaining key, handshake hash, and each derived key.
pub const KEY_LEN: usize = 32;

const _: () = assert!(libcrux_ml_kem::KEY_GENERATION_SEED_SIZE == SEED_LEN);
const _: () = assert!(libcrux_ml_kem::SHARED_SECRET_SIZE == SS_LEN);
const _: () = assert!(libcrux_ml_kem::ENCAPS_SEED_SIZE == RAND_LEN);

/// The handle is unknown: never issued, already used by [`decapsulate`], or
/// freed.
pub const ERR_PQ_HANDLE: i32 = -8;
/// A wrong-length input, an encapsulation key that fails FIPS 203's check,
/// or a link label the combiner doesn't know.
pub const ERR_PQ_INVALID: i32 = -9;

/// The combiner's context string (section 2.2).
pub const COMBINER_CONTEXT: &[u8] = b"domovoi-pq-hybrid-v1";
/// The link labels the combiner accepts (section 2.2).
pub const LINK_LABELS: [&str; 3] = ["fh-session", "fh-pairing", "away"];

/// At most this many key pairs wait for their ciphertext at once; a phone
/// has one connection in progress, so more means handles are leaking.
const MAX_HANDLES: usize = 64;

type Dk = Zeroizing<[u8; DK_LEN]>;

static KEYS: Mutex<BTreeMap<u64, Box<Dk>>> = Mutex::new(BTreeMap::new());
static NEXT_HANDLE: AtomicU64 = AtomicU64::new(1);

/// Copy a libcrux private key into wiped storage and wipe libcrux's copy.
fn take_private(sk: MlKem768PrivateKey) -> Box<Dk> {
    let mut stored: Box<Dk> = Box::new(Zeroizing::new([0u8; DK_LEN]));
    let dst: &mut [u8; DK_LEN] = &mut stored;
    dst.copy_from_slice(sk.as_slice());
    wipe(sk);
    stored
}

fn wipe(sk: MlKem768PrivateKey) {
    let mut raw: [u8; DK_LEN] = sk.into();
    raw.zeroize();
}

/// ML-KEM-768 key generation from `d || z`: the private key (wiped storage)
/// and `ek`.
pub(crate) fn generate(seed: &[u8; SEED_LEN]) -> (Box<Dk>, [u8; EK_LEN]) {
    let pair = mlkem768::generate_key_pair(*seed);
    let (sk, pk) = pair.into_parts();
    let ek: [u8; EK_LEN] = pk.into();
    (take_private(sk), ek)
}

/// ML-KEM-768 decapsulation with a private key held here.
pub(crate) fn decapsulate_with(dk: &[u8; DK_LEN], ct: &[u8; CT_LEN]) -> Zeroizing<[u8; SS_LEN]> {
    let sk = MlKem768PrivateKey::from(dk);
    let ct = MlKem768Ciphertext::from(ct);
    let ss = Zeroizing::new(mlkem768::decapsulate(&sk, &ct));
    wipe(sk);
    ss
}

fn insert(dk: Box<Dk>) -> Result<u64, i32> {
    let mut keys = lock(&KEYS);
    if keys.len() >= MAX_HANDLES {
        super::set_error("too many ML-KEM key pairs waiting: free the ones not used");
        return Err(ERR_FAILED);
    }
    let handle = NEXT_HANDLE.fetch_add(1, Ordering::SeqCst);
    keys.insert(handle, dk);
    Ok(handle)
}

/// A fresh ML-KEM-768 key pair for one connection: writes `ek` (exactly
/// [`EK_LEN`] bytes) and returns the private key's handle (always > 0).
pub fn keygen(ek_out: &mut [u8]) -> Result<u64, i32> {
    let mut seed = Zeroizing::new([0u8; SEED_LEN]);
    if getrandom::fill(&mut seed[..]).is_err() {
        super::set_error("no randomness for ML-KEM key generation");
        return Err(ERR_FAILED);
    }
    keygen_from_seed(&seed, ek_out)
}

/// [`keygen`] from a given `d || z` (the known-answer tests).
pub fn keygen_from_seed(seed: &[u8; SEED_LEN], ek_out: &mut [u8]) -> Result<u64, i32> {
    if ek_out.len() != EK_LEN {
        return Err(ERR_PQ_INVALID);
    }
    let (dk, ek) = generate(seed);
    let handle = insert(dk)?;
    ek_out.copy_from_slice(&ek);
    Ok(handle)
}

/// Decapsulate `ct` with the handle's private key, then drop the key: the
/// handle is used up whatever happens (a wrong-length `ct` included).
/// A `ct` that isn't the one made for this key still gives a secret (FIPS
/// 203's implicit rejection), just a different one: the first transport
/// frame then fails to decrypt.
pub fn decapsulate(handle: u64, ct: &[u8]) -> Result<Zeroizing<[u8; SS_LEN]>, i32> {
    let dk = lock(&KEYS).remove(&handle).ok_or(ERR_PQ_HANDLE)?;
    let ct: &[u8; CT_LEN] = ct.try_into().map_err(|_| ERR_PQ_INVALID)?;
    let dk: &[u8; DK_LEN] = &dk;
    Ok(decapsulate_with(dk, ct))
}

/// Drop a handle without using it (a connection that ended early). True if
/// it was there.
pub fn free(handle: u64) -> bool {
    lock(&KEYS).remove(&handle).is_some()
}

/// How many key pairs are waiting (the tests).
#[cfg(test)]
pub(crate) fn outstanding() -> usize {
    lock(&KEYS).len()
}

/// FIPS 203's encapsulation-key check (the length, and every coefficient
/// below the modulus).
pub fn validate_ek(ek: &[u8]) -> bool {
    match <&[u8; EK_LEN]>::try_from(ek) {
        Ok(ek) => mlkem768::validate_public_key(&MlKem768PublicKey::from(ek)),
        Err(_) => false,
    }
}

/// The answerer's side, for tests and a loopback house: check `ek`, then
/// encapsulate to it with the given randomness `m`. Returns `(ct, ss)`.
pub fn encapsulate(ek: &[u8], randomness: &[u8; RAND_LEN]) -> Result<([u8; CT_LEN], Zeroizing<[u8; SS_LEN]>), i32> {
    let ek: &[u8; EK_LEN] = ek.try_into().map_err(|_| ERR_PQ_INVALID)?;
    let pk = MlKem768PublicKey::from(ek);
    if !mlkem768::validate_public_key(&pk) {
        return Err(ERR_PQ_INVALID);
    }
    let (ct, ss) = mlkem768::encapsulate(&pk, *randomness);
    let ct: [u8; CT_LEN] = ct.into();
    Ok((ct, Zeroizing::new(ss)))
}

/// [`encapsulate`] with fresh randomness.
pub fn encapsulate_random(ek: &[u8]) -> Result<([u8; CT_LEN], Zeroizing<[u8; SS_LEN]>), i32> {
    let mut m = Zeroizing::new([0u8; RAND_LEN]);
    if getrandom::fill(&mut m[..]).is_err() {
        super::set_error("no randomness for ML-KEM encapsulation");
        return Err(ERR_FAILED);
    }
    encapsulate(ek, &m)
}

/// What the combiner gives: the two transport keys (by direction: `k_i2r`
/// carries caller to answerer) and `h_pq`, which replaces the handshake hash
/// for anything that reads it later.
pub struct Hybrid {
    pub k_i2r: Zeroizing<[u8; KEY_LEN]>,
    pub k_r2i: Zeroizing<[u8; KEY_LEN]>,
    pub h_pq: [u8; KEY_LEN],
}

/// The hybrid combiner (PQ-HYBRID.md 2.2), in place of Noise's `Split()`:
///
/// ```text
/// ikm  = ss_kem || ck
/// salt = h
/// info = "domovoi-pq-hybrid-v1" || link_label || SHA-256(ek) || SHA-256(ct)
/// okm  = HKDF-SHA256(salt, ikm, info, 64);  k_i2r = okm[0:32], k_r2i = okm[32:64]
/// h_pq = SHA-256(h || "domovoi-pq-hybrid-v1" || SHA-256(ek) || SHA-256(ct))
/// ```
///
/// `link_label` is one of [`LINK_LABELS`]; `ek` and `ct` must be ML-KEM-768
/// sized.
pub fn combine(
    ss_kem: &[u8; SS_LEN],
    ck: &[u8; KEY_LEN],
    h: &[u8; KEY_LEN],
    link_label: &str,
    ek: &[u8],
    ct: &[u8],
) -> Result<Hybrid, i32> {
    if !LINK_LABELS.contains(&link_label) || ek.len() != EK_LEN || ct.len() != CT_LEN {
        return Err(ERR_PQ_INVALID);
    }
    let ek_hash = Sha256::digest(ek);
    let ct_hash = Sha256::digest(ct);

    let mut ikm = Zeroizing::new([0u8; SS_LEN + KEY_LEN]);
    ikm[..SS_LEN].copy_from_slice(ss_kem);
    ikm[SS_LEN..].copy_from_slice(ck);
    let mut info = Vec::with_capacity(COMBINER_CONTEXT.len() + link_label.len() + 64);
    info.extend_from_slice(COMBINER_CONTEXT);
    info.extend_from_slice(link_label.as_bytes());
    info.extend_from_slice(ek_hash.as_slice());
    info.extend_from_slice(ct_hash.as_slice());

    let mut okm = Zeroizing::new([0u8; 2 * KEY_LEN]);
    Hkdf::<Sha256>::new(Some(&h[..]), &ikm[..]).expand(&info, &mut okm[..]).map_err(|_| ERR_FAILED)?;
    let mut k_i2r = Zeroizing::new([0u8; KEY_LEN]);
    let mut k_r2i = Zeroizing::new([0u8; KEY_LEN]);
    k_i2r.copy_from_slice(&okm[..KEY_LEN]);
    k_r2i.copy_from_slice(&okm[KEY_LEN..]);

    let mut d = Sha256::new();
    d.update(h);
    d.update(COMBINER_CONTEXT);
    d.update(ek_hash.as_slice());
    d.update(ct_hash.as_slice());
    let mut h_pq = [0u8; KEY_LEN];
    h_pq.copy_from_slice(d.finalize().as_slice());
    Ok(Hybrid { k_i2r, k_r2i, h_pq })
}

// ── C ABI (the iPhone app; include/domovoi_tor.h) ─────────────────────────

/// # Safety
/// `p` is null or points at `len` readable bytes.
unsafe fn bytes<'a>(p: *const u8, len: usize) -> Option<&'a [u8]> {
    if p.is_null() {
        None
    } else {
        Some(std::slice::from_raw_parts(p, len))
    }
}

/// # Safety
/// `p` is null or points at `len` writable bytes.
unsafe fn bytes_mut<'a>(p: *mut u8, len: usize) -> Option<&'a mut [u8]> {
    if p.is_null() {
        None
    } else {
        Some(std::slice::from_raw_parts_mut(p, len))
    }
}

/// # Safety
/// `p` is null or points at `N` readable bytes.
unsafe fn array<'a, const N: usize>(p: *const u8) -> Option<&'a [u8; N]> {
    if p.is_null() {
        None
    } else {
        Some(&*(p as *const [u8; N]))
    }
}

/// A fresh key pair: `ek` into `ek_out` (`ek_len` must be 1184), the handle
/// into `*handle_out`. DTOR_OK or an error.
///
/// # Safety
/// `ek_out` points at `ek_len` writable bytes; `handle_out` at a u64.
#[no_mangle]
pub unsafe extern "C" fn dtor_pq_keygen(ek_out: *mut u8, ek_len: usize, handle_out: *mut u64) -> i32 {
    super::guarded(|| {
        let Some(ek) = bytes_mut(ek_out, ek_len) else { return ERR_PQ_INVALID };
        if handle_out.is_null() {
            return ERR_PQ_INVALID;
        }
        match keygen(ek) {
            Ok(h) => {
                *handle_out = h;
                super::OK
            }
            Err(e) => e,
        }
    })
}

/// Decapsulate `ct` (`ct_len` 1088) with the handle's key, which is used up;
/// the 32-byte secret into `ss_out` (`ss_len` 32).
///
/// # Safety
/// `ct` points at `ct_len` readable bytes; `ss_out` at `ss_len` writable ones.
#[no_mangle]
pub unsafe extern "C" fn dtor_pq_decapsulate(handle: u64, ct: *const u8, ct_len: usize, ss_out: *mut u8, ss_len: usize) -> i32 {
    super::guarded(|| {
        let (Some(ct), Some(out)) = (bytes(ct, ct_len), bytes_mut(ss_out, ss_len)) else {
            free(handle);
            return ERR_PQ_INVALID;
        };
        if out.len() != SS_LEN {
            free(handle);
            return ERR_PQ_INVALID;
        }
        match decapsulate(handle, ct) {
            Ok(ss) => {
                out.copy_from_slice(&ss[..]);
                super::OK
            }
            Err(e) => e,
        }
    })
}

/// Drop a handle that won't be used. Harmless for an unknown one.
#[no_mangle]
pub extern "C" fn dtor_pq_free(handle: u64) {
    let _ = super::guarded(|| {
        free(handle);
        super::OK
    });
}

/// DTOR_OK if `ek` passes FIPS 203's encapsulation-key check, else
/// DTOR_ERR_PQ_INVALID.
///
/// # Safety
/// `ek` points at `ek_len` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn dtor_pq_validate_ek(ek: *const u8, ek_len: usize) -> i32 {
    super::guarded(|| match bytes(ek, ek_len) {
        Some(ek) if validate_ek(ek) => super::OK,
        _ => ERR_PQ_INVALID,
    })
}

/// The answerer's side (tests, a loopback house): check `ek`, then
/// encapsulate. `randomness` is 32 bytes, or null for fresh randomness.
/// `ct_out` (1088) and `ss_out` (32) receive the results.
///
/// # Safety
/// Each pointer points at the length given with it (`randomness`: 32 bytes,
/// or null).
#[no_mangle]
pub unsafe extern "C" fn dtor_pq_encapsulate(
    ek: *const u8,
    ek_len: usize,
    randomness: *const u8,
    ct_out: *mut u8,
    ct_len: usize,
    ss_out: *mut u8,
    ss_len: usize,
) -> i32 {
    super::guarded(|| {
        let (Some(ek), Some(ct_o), Some(ss_o)) = (bytes(ek, ek_len), bytes_mut(ct_out, ct_len), bytes_mut(ss_out, ss_len)) else {
            return ERR_PQ_INVALID;
        };
        if ct_o.len() != CT_LEN || ss_o.len() != SS_LEN {
            return ERR_PQ_INVALID;
        }
        let made = match array::<RAND_LEN>(randomness) {
            Some(m) => encapsulate(ek, m),
            None => encapsulate_random(ek),
        };
        match made {
            Ok((ct, ss)) => {
                ct_o.copy_from_slice(&ct);
                ss_o.copy_from_slice(&ss[..]);
                super::OK
            }
            Err(e) => e,
        }
    })
}

/// The hybrid combiner ([`combine`]). `ss_kem`, `ck`, `h` and the three
/// outputs are 32 bytes each; `label` is "fh-session", "fh-pairing" or
/// "away".
///
/// # Safety
/// The 32-byte pointers point at 32 bytes; `label` is a NUL-terminated
/// string; `ek` and `ct` point at the lengths given.
#[no_mangle]
pub unsafe extern "C" fn dtor_pq_combine(
    ss_kem: *const u8,
    ck: *const u8,
    h: *const u8,
    label: *const std::ffi::c_char,
    ek: *const u8,
    ek_len: usize,
    ct: *const u8,
    ct_len: usize,
    k_i2r_out: *mut u8,
    k_r2i_out: *mut u8,
    h_pq_out: *mut u8,
) -> i32 {
    super::guarded(|| {
        let (Some(ss), Some(ck), Some(h), Some(label), Some(ek), Some(ct)) = (
            array::<SS_LEN>(ss_kem),
            array::<KEY_LEN>(ck),
            array::<KEY_LEN>(h),
            super::c_str(label),
            bytes(ek, ek_len),
            bytes(ct, ct_len),
        ) else {
            return ERR_PQ_INVALID;
        };
        let (Some(o1), Some(o2), Some(o3)) = (bytes_mut(k_i2r_out, KEY_LEN), bytes_mut(k_r2i_out, KEY_LEN), bytes_mut(h_pq_out, KEY_LEN)) else {
            return ERR_PQ_INVALID;
        };
        match combine(ss, ck, h, label, ek, ct) {
            Ok(k) => {
                o1.copy_from_slice(&k.k_i2r[..]);
                o2.copy_from_slice(&k.k_r2i[..]);
                o3.copy_from_slice(&k.h_pq);
                super::OK
            }
            Err(e) => e,
        }
    })
}

// ── JNI (the Android app: com.domovoi.app.away.HybridKem) ─────────────────

#[cfg(target_os = "android")]
mod android {
    use super::*;
    use jni::objects::{JByteArray, JClass, JString};
    use jni::sys::{jint, jlong};
    use jni::JNIEnv;

    fn read(env: &JNIEnv, a: &JByteArray) -> Option<Vec<u8>> {
        if a.is_null() {
            return None;
        }
        env.convert_byte_array(a).ok()
    }

    /// Writes `data` into `a`, which must be exactly as long.
    fn write(env: &JNIEnv, a: &JByteArray, data: &[u8]) -> bool {
        if a.is_null() || env.get_array_length(a).ok() != Some(data.len() as i32) {
            return false;
        }
        let signed: Zeroizing<Vec<i8>> = Zeroizing::new(data.iter().map(|&b| b as i8).collect());
        env.set_byte_array_region(a, 0, &signed).is_ok()
    }

    fn array_of<const N: usize>(v: Option<Vec<u8>>) -> Option<Zeroizing<[u8; N]>> {
        let mut v = Zeroizing::new(v?);
        let mut out = Zeroizing::new([0u8; N]);
        if v.len() != N {
            return None;
        }
        out.copy_from_slice(&v[..]);
        v.zeroize();
        Some(out)
    }

    /// `ekOut` is 1184 bytes. Returns the handle (> 0) or a negative code.
    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_HybridKem_nativeKeygen(env: JNIEnv, _class: JClass, ek_out: JByteArray) -> jlong {
        let mut result: jlong = ERR_FAILED as jlong;
        let code = super::super::guarded(|| {
            let mut ek = [0u8; EK_LEN];
            match keygen(&mut ek) {
                Ok(h) => {
                    if write(&env, &ek_out, &ek) {
                        result = h as jlong;
                        super::super::OK
                    } else {
                        free(h);
                        ERR_PQ_INVALID
                    }
                }
                Err(e) => e,
            }
        });
        if code == super::super::OK {
            result
        } else {
            code as jlong
        }
    }

    /// `ct` is 1088 bytes, `ssOut` 32. The handle is used up.
    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_HybridKem_nativeDecapsulate(
        env: JNIEnv,
        _class: JClass,
        handle: jlong,
        ct: JByteArray,
        ss_out: JByteArray,
    ) -> jint {
        let ct = read(&env, &ct);
        super::super::guarded(|| {
            let Some(ct) = ct else {
                free(handle as u64);
                return ERR_PQ_INVALID;
            };
            match decapsulate(handle as u64, &ct) {
                Ok(ss) if write(&env, &ss_out, &ss[..]) => super::super::OK,
                Ok(_) => ERR_PQ_INVALID,
                Err(e) => e,
            }
        })
    }

    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_HybridKem_nativeFree(_env: JNIEnv, _class: JClass, handle: jlong) {
        let _ = super::super::guarded(|| {
            free(handle as u64);
            super::super::OK
        });
    }

    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_HybridKem_nativeValidateEk(env: JNIEnv, _class: JClass, ek: JByteArray) -> jint {
        let ek = read(&env, &ek);
        super::super::guarded(|| match ek {
            Some(ek) if validate_ek(&ek) => super::super::OK,
            _ => ERR_PQ_INVALID,
        })
    }

    /// `randomness` is 32 bytes or null (fresh); `ctOut` 1088, `ssOut` 32.
    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_HybridKem_nativeEncapsulate(
        env: JNIEnv,
        _class: JClass,
        ek: JByteArray,
        randomness: JByteArray,
        ct_out: JByteArray,
        ss_out: JByteArray,
    ) -> jint {
        let ek = read(&env, &ek);
        let m = if randomness.is_null() { None } else { Some(array_of::<RAND_LEN>(read(&env, &randomness))) };
        super::super::guarded(|| {
            let Some(ek) = ek else { return ERR_PQ_INVALID };
            let made = match &m {
                None => encapsulate_random(&ek),
                Some(Some(m)) => encapsulate(&ek, m),
                Some(None) => return ERR_PQ_INVALID,
            };
            match made {
                Ok((ct, ss)) if write(&env, &ct_out, &ct) && write(&env, &ss_out, &ss[..]) => super::super::OK,
                Ok(_) => ERR_PQ_INVALID,
                Err(e) => e,
            }
        })
    }

    /// The combiner: `ssKem`, `ck`, `h` and the three outputs 32 bytes each.
    #[no_mangle]
    pub extern "system" fn Java_com_domovoi_app_away_HybridKem_nativeCombine(
        mut env: JNIEnv,
        _class: JClass,
        ss_kem: JByteArray,
        ck: JByteArray,
        h: JByteArray,
        label: JString,
        ek: JByteArray,
        ct: JByteArray,
        k_i2r_out: JByteArray,
        k_r2i_out: JByteArray,
        h_pq_out: JByteArray,
    ) -> jint {
        let ss = array_of::<SS_LEN>(read(&env, &ss_kem));
        let ckv = array_of::<KEY_LEN>(read(&env, &ck));
        let hv = array_of::<KEY_LEN>(read(&env, &h));
        let label: Option<String> = if label.is_null() { None } else { env.get_string(&label).ok().map(|s| s.into()) };
        let ek = read(&env, &ek);
        let ct = read(&env, &ct);
        super::super::guarded(|| {
            let (Some(ss), Some(ckv), Some(hv), Some(label), Some(ek), Some(ct)) = (&ss, &ckv, &hv, &label, &ek, &ct) else {
                return ERR_PQ_INVALID;
            };
            match combine(ss, ckv, hv, label, ek, ct) {
                Ok(k) if write(&env, &k_i2r_out, &k.k_i2r[..]) && write(&env, &k_r2i_out, &k.k_r2i[..]) && write(&env, &h_pq_out, &k.h_pq) => {
                    super::super::OK
                }
                Ok(_) => ERR_PQ_INVALID,
                Err(e) => e,
            }
        })
    }
}

#[cfg(test)]
#[path = "pq_tests.rs"]
mod tests;

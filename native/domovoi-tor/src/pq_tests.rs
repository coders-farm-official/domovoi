//! ML-KEM-768 and the combiner (src/pq.rs): FIPS 203 final known answers
//! (NIST ACVP, C2SP CCTV; testdata/mlkem768_vectors.json says where each came
//! from), the handle rules, the C ABI, the build guards (libcrux pinned,
//! `kyber` off), and the shared vector file the other platforms read
//! (domovoi/tests/vectors/pq_hybrid.json, skipped while it doesn't exist).

use super::*;
use crate::{ERR_FAILED, OK};
use serde_json::Value;
use std::path::PathBuf;

/// The handle table is shared: tests that count it run one at a time.
static SERIAL: Mutex<()> = Mutex::new(());

fn crate_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn unhex(s: &str) -> Vec<u8> {
    let s = s.trim();
    assert!(s.len() % 2 == 0, "odd hex length");
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).expect("hex"))
        .collect()
}

fn hexs(v: &Value, k: &str) -> Vec<u8> {
    unhex(v[k].as_str().unwrap_or_else(|| panic!("{k} missing")))
}

fn arr<const N: usize>(v: &[u8]) -> [u8; N] {
    v.try_into().unwrap_or_else(|_| panic!("want {N} bytes, got {}", v.len()))
}

fn vectors() -> Value {
    let p = crate_dir().join("testdata/mlkem768_vectors.json");
    serde_json::from_str(&std::fs::read_to_string(p).unwrap()).unwrap()
}

/// The private key a handle holds (tests only: nothing else can read it).
fn peek(handle: u64) -> Vec<u8> {
    lock(&KEYS).get(&handle).map(|dk| dk.to_vec()).expect("handle")
}

fn dk_handle(dk: &[u8]) -> u64 {
    let mut b: Box<Dk> = Box::new(Zeroizing::new([0u8; DK_LEN]));
    let dst: &mut [u8; DK_LEN] = &mut b;
    dst.copy_from_slice(dk);
    insert(b).unwrap()
}

// ── Known answers ─────────────────────────────────────────────────────────

#[test]
fn acvp_keygen_from_seed() {
    let _g = lock(&SERIAL);
    let v = vectors();
    let cases = v["keygen"].as_array().unwrap();
    assert!(!cases.is_empty());
    for t in cases {
        let mut seed = hexs(t, "d");
        seed.extend(hexs(t, "z"));
        let mut ek = [0u8; EK_LEN];
        let h = keygen_from_seed(&arr(&seed), &mut ek).unwrap();
        assert_eq!(ek.to_vec(), hexs(t, "ek"), "tcId {}", t["tcId"]);
        assert_eq!(peek(h), hexs(t, "dk"), "tcId {}", t["tcId"]);
        assert!(free(h));
    }
}

#[test]
fn acvp_encapsulate_with_fixed_randomness_then_decapsulate() {
    let _g = lock(&SERIAL);
    let v = vectors();
    for t in v["encaps"].as_array().unwrap() {
        let (ct, ss) = encapsulate(&hexs(t, "ek"), &arr(&hexs(t, "m"))).unwrap();
        assert_eq!(ct.to_vec(), hexs(t, "c"), "tcId {}", t["tcId"]);
        assert_eq!(ss.to_vec(), hexs(t, "k"), "tcId {}", t["tcId"]);
        let h = dk_handle(&hexs(t, "dk"));
        assert_eq!(decapsulate(h, &ct).unwrap().to_vec(), hexs(t, "k"));
    }
}

#[test]
fn acvp_decapsulate_including_modified_ciphertexts() {
    let _g = lock(&SERIAL);
    let v = vectors();
    let cases = v["decaps"].as_array().unwrap();
    assert!(cases.iter().any(|t| t["reason"] == "modified ciphertext"), "implicit rejection cases present");
    for t in cases {
        let h = dk_handle(&hexs(t, "dk"));
        assert_eq!(decapsulate(h, &hexs(t, "c")).unwrap().to_vec(), hexs(t, "k"), "tcId {} ({})", t["tcId"], t["reason"]);
    }
}

#[test]
fn acvp_encapsulation_key_check() {
    let v = vectors();
    let cases = v["ek_check"].as_array().unwrap();
    assert!(cases.iter().any(|t| t["valid"] == false));
    for t in cases {
        let ek = hexs(t, "ek");
        let valid = t["valid"].as_bool().unwrap();
        assert_eq!(validate_ek(&ek), valid, "tcId {} ({})", t["tcId"], t["reason"]);
        assert_eq!(encapsulate(&ek, &[7u8; RAND_LEN]).is_ok(), valid, "tcId {}", t["tcId"]);
    }
}

#[test]
fn cctv_strcmp_decapsulation() {
    let _g = lock(&SERIAL);
    let v = vectors();
    let t = &v["cctv_strcmp"];
    let h = dk_handle(&hexs(t, "dk"));
    assert_eq!(decapsulate(h, &hexs(t, "c")).unwrap().to_vec(), hexs(t, "k"));
}

#[test]
fn cctv_unlucky_sampling() {
    let _g = lock(&SERIAL);
    let v = vectors();
    let t = &v["cctv_unlucky"];
    let (ct, ss) = encapsulate(&hexs(t, "ek"), &arr(&hexs(t, "m"))).unwrap();
    assert_eq!(ct.to_vec(), hexs(t, "c"));
    assert_eq!(ss.to_vec(), hexs(t, "k"));
    let h = dk_handle(&hexs(t, "dk"));
    assert_eq!(decapsulate(h, &ct).unwrap().to_vec(), hexs(t, "k"));
}

#[test]
fn cctv_modulus_keys_are_refused() {
    let v = vectors();
    let keys = v["cctv_modulus"].as_array().unwrap();
    assert!(keys.len() > 10);
    for k in keys {
        let ek = unhex(k.as_str().unwrap());
        assert!(!validate_ek(&ek));
        assert_eq!(encapsulate(&ek, &[1u8; RAND_LEN]).err(), Some(ERR_PQ_INVALID));
    }
}

#[test]
fn a_coefficient_at_the_modulus_is_refused() {
    let _g = lock(&SERIAL);
    let mut ek = [0u8; EK_LEN];
    let h = keygen(&mut ek).unwrap();
    assert!(validate_ek(&ek));
    // The first coefficient (12 bits, little-endian) set to q = 3329 = 0xD01.
    let mut bad = ek;
    bad[0] = 0x01;
    bad[1] = (bad[1] & 0xF0) | 0x0D;
    assert!(!validate_ek(&bad));
    assert_eq!(encapsulate(&bad, &[0u8; RAND_LEN]).err(), Some(ERR_PQ_INVALID));
    // q - 1 is fine.
    bad[0] = 0x00;
    assert!(validate_ek(&bad));
    free(h);
}

#[test]
fn wrong_lengths_are_refused() {
    let _g = lock(&SERIAL);
    let mut short = [0u8; EK_LEN - 1];
    assert_eq!(keygen(&mut short).err(), Some(ERR_PQ_INVALID));
    assert!(!validate_ek(&[0u8; EK_LEN + 1]));
    assert_eq!(encapsulate(&[0u8; 10], &[0u8; RAND_LEN]).err(), Some(ERR_PQ_INVALID));
    let mut ek = [0u8; EK_LEN];
    let h = keygen(&mut ek).unwrap();
    assert_eq!(decapsulate(h, &[0u8; CT_LEN - 1]).err(), Some(ERR_PQ_INVALID));
    // ...and that used the handle up.
    assert_eq!(decapsulate(h, &[0u8; CT_LEN]).err(), Some(ERR_PQ_HANDLE));
}

// ── Handles ───────────────────────────────────────────────────────────────

#[test]
fn round_trip_and_one_use_handles() {
    let _g = lock(&SERIAL);
    let before = outstanding();
    let mut ek = [0u8; EK_LEN];
    let h = keygen(&mut ek).unwrap();
    assert!(h > 0);
    assert_eq!(outstanding(), before + 1);
    let (ct, ss) = encapsulate_random(&ek).unwrap();
    assert_eq!(decapsulate(h, &ct).unwrap().to_vec(), ss.to_vec());
    assert_eq!(outstanding(), before);
    assert_eq!(decapsulate(h, &ct).err(), Some(ERR_PQ_HANDLE));
    assert!(!free(h));
    assert_eq!(decapsulate(0, &ct).err(), Some(ERR_PQ_HANDLE));
}

#[test]
fn a_flipped_ciphertext_bit_gives_a_different_secret() {
    let _g = lock(&SERIAL);
    let mut ek = [0u8; EK_LEN];
    let h = keygen(&mut ek).unwrap();
    let (mut ct, ss) = encapsulate_random(&ek).unwrap();
    ct[100] ^= 0x04;
    let got = decapsulate(h, &ct).unwrap();
    assert_ne!(got.to_vec(), ss.to_vec());
}

#[test]
fn fresh_keys_differ() {
    let _g = lock(&SERIAL);
    let (mut a, mut b) = ([0u8; EK_LEN], [0u8; EK_LEN]);
    let ha = keygen(&mut a).unwrap();
    let hb = keygen(&mut b).unwrap();
    assert_ne!(ha, hb);
    assert_ne!(a.to_vec(), b.to_vec());
    assert!(free(ha) && free(hb));
}

#[test]
fn freed_handles_are_gone_and_leaks_are_capped() {
    let _g = lock(&SERIAL);
    let before = outstanding();
    let mut ek = [0u8; EK_LEN];
    let mut hs = Vec::new();
    while outstanding() < MAX_HANDLES {
        hs.push(keygen(&mut ek).unwrap());
    }
    assert_eq!(keygen(&mut ek).err(), Some(ERR_FAILED));
    for h in hs {
        assert!(free(h));
    }
    assert_eq!(outstanding(), before);
    let h = keygen(&mut ek).unwrap();
    assert!(free(h));
}

// ── The combiner ──────────────────────────────────────────────────────────

fn check_combiner_case(t: &Value) {
    let label = t["label"].as_str().unwrap();
    let ss = if t.get("ss_kem").is_some() { hexs(t, "ss_kem") } else { hexs(t, "ss") };
    let k = combine(&arr(&ss), &arr(&hexs(t, "ck")), &arr(&hexs(t, "h")), label, &hexs(t, "ek"), &hexs(t, "ct")).unwrap();
    assert_eq!(k.k_i2r.to_vec(), hexs(t, "k_i2r"), "{label}: k_i2r");
    assert_eq!(k.k_r2i.to_vec(), hexs(t, "k_r2i"), "{label}: k_r2i");
    assert_eq!(k.h_pq.to_vec(), hexs(t, "h_pq"), "{label}: h_pq");
}

#[test]
fn combiner_known_answers() {
    let v = vectors();
    let cases = v["combiner"].as_array().unwrap();
    assert_eq!(cases.len(), 3);
    for t in cases {
        check_combiner_case(t);
    }
}

#[test]
fn combiner_directions_labels_and_inputs_all_matter() {
    let ek = [3u8; EK_LEN];
    let ct = [4u8; CT_LEN];
    let base = combine(&[1; 32], &[2; 32], &[5; 32], "away", &ek, &ct).unwrap();
    assert_ne!(base.k_i2r.to_vec(), base.k_r2i.to_vec());
    let other_label = combine(&[1; 32], &[2; 32], &[5; 32], "fh-session", &ek, &ct).unwrap();
    assert_ne!(base.k_i2r.to_vec(), other_label.k_i2r.to_vec());
    // Same h_pq whatever the label: it binds the transcript, not the link.
    assert_eq!(base.h_pq, other_label.h_pq);
    let other_ss = combine(&[9; 32], &[2; 32], &[5; 32], "away", &ek, &ct).unwrap();
    assert_ne!(base.k_i2r.to_vec(), other_ss.k_i2r.to_vec());
    let other_ck = combine(&[1; 32], &[9; 32], &[5; 32], "away", &ek, &ct).unwrap();
    assert_ne!(base.k_i2r.to_vec(), other_ck.k_i2r.to_vec());
    let mut ct2 = ct;
    ct2[0] ^= 1;
    let other_ct = combine(&[1; 32], &[2; 32], &[5; 32], "away", &ek, &ct2).unwrap();
    assert_ne!(base.k_i2r.to_vec(), other_ct.k_i2r.to_vec());
    assert_ne!(base.h_pq, other_ct.h_pq);
    assert_eq!(combine(&[1; 32], &[2; 32], &[5; 32], "away2", &ek, &ct).err(), Some(ERR_PQ_INVALID));
    assert_eq!(combine(&[1; 32], &[2; 32], &[5; 32], "away", &ek[1..], &ct).err(), Some(ERR_PQ_INVALID));
}

// ── The C ABI ─────────────────────────────────────────────────────────────

#[test]
fn c_abi_round_trip() {
    let _g = lock(&SERIAL);
    let mut ek = [0u8; EK_LEN];
    let mut handle = 0u64;
    unsafe {
        assert_eq!(dtor_pq_keygen(ek.as_mut_ptr(), ek.len(), &mut handle), OK);
        assert!(handle > 0);
        assert_eq!(dtor_pq_validate_ek(ek.as_ptr(), ek.len()), OK);
        let (mut ct, mut ss_a, mut ss_b) = ([0u8; CT_LEN], [0u8; SS_LEN], [0u8; SS_LEN]);
        assert_eq!(
            dtor_pq_encapsulate(ek.as_ptr(), ek.len(), std::ptr::null(), ct.as_mut_ptr(), ct.len(), ss_a.as_mut_ptr(), ss_a.len()),
            OK
        );
        assert_eq!(dtor_pq_decapsulate(handle, ct.as_ptr(), ct.len(), ss_b.as_mut_ptr(), ss_b.len()), OK);
        assert_eq!(ss_a, ss_b);
        assert_eq!(dtor_pq_decapsulate(handle, ct.as_ptr(), ct.len(), ss_b.as_mut_ptr(), ss_b.len()), ERR_PQ_HANDLE);

        let label = std::ffi::CString::new("away").unwrap();
        let (mut a, mut b, mut c) = ([0u8; 32], [0u8; 32], [0u8; 32]);
        let ck = [2u8; 32];
        let h = [5u8; 32];
        assert_eq!(
            dtor_pq_combine(
                ss_a.as_ptr(), ck.as_ptr(), h.as_ptr(), label.as_ptr(), ek.as_ptr(), ek.len(), ct.as_ptr(), ct.len(),
                a.as_mut_ptr(), b.as_mut_ptr(), c.as_mut_ptr()
            ),
            OK
        );
        let k = combine(&ss_a, &ck, &h, "away", &ek, &ct).unwrap();
        assert_eq!(a.to_vec(), k.k_i2r.to_vec());
        assert_eq!(b.to_vec(), k.k_r2i.to_vec());
        assert_eq!(c, k.h_pq);

        // Fixed randomness reproduces a known answer.
        let v = vectors();
        let t = &v["encaps"][0];
        let (ek0, m0) = (hexs(t, "ek"), hexs(t, "m"));
        assert_eq!(
            dtor_pq_encapsulate(ek0.as_ptr(), ek0.len(), m0.as_ptr(), ct.as_mut_ptr(), ct.len(), ss_a.as_mut_ptr(), ss_a.len()),
            OK
        );
        assert_eq!(ct.to_vec(), hexs(t, "c"));
        assert_eq!(ss_a.to_vec(), hexs(t, "k"));

        // Refusals: an invalid key, null and short buffers.
        let mut bad = ek;
        bad[0] = 0x01;
        bad[1] = (bad[1] & 0xF0) | 0x0F;
        assert_eq!(dtor_pq_validate_ek(bad.as_ptr(), bad.len()), ERR_PQ_INVALID);
        assert_eq!(
            dtor_pq_encapsulate(bad.as_ptr(), bad.len(), std::ptr::null(), ct.as_mut_ptr(), ct.len(), ss_a.as_mut_ptr(), ss_a.len()),
            ERR_PQ_INVALID
        );
        assert_eq!(dtor_pq_validate_ek(std::ptr::null(), EK_LEN), ERR_PQ_INVALID);
        assert_eq!(dtor_pq_keygen(ek.as_mut_ptr(), 10, &mut handle), ERR_PQ_INVALID);
        assert_eq!(dtor_pq_keygen(ek.as_mut_ptr(), ek.len(), std::ptr::null_mut()), ERR_PQ_INVALID);

        // A short ss buffer still uses the handle up.
        assert_eq!(dtor_pq_keygen(ek.as_mut_ptr(), ek.len(), &mut handle), OK);
        assert_eq!(dtor_pq_decapsulate(handle, ct.as_ptr(), ct.len(), ss_b.as_mut_ptr(), 16), ERR_PQ_INVALID);
        assert_eq!(dtor_pq_decapsulate(handle, ct.as_ptr(), ct.len(), ss_b.as_mut_ptr(), ss_b.len()), ERR_PQ_HANDLE);
        dtor_pq_free(handle);
        dtor_pq_free(12345678);
    }
}

#[test]
fn the_header_declares_the_c_abi() {
    let h = std::fs::read_to_string(crate_dir().join("include/domovoi_tor_pq.h")).unwrap();
    let map = std::fs::read_to_string(crate_dir().join("include/module.modulemap")).unwrap();
    assert!(map.contains("header \"domovoi_tor_pq.h\""), "the module map lists domovoi_tor_pq.h");
    for f in ["dtor_pq_keygen", "dtor_pq_decapsulate", "dtor_pq_free", "dtor_pq_validate_ek", "dtor_pq_encapsulate", "dtor_pq_combine"] {
        assert!(h.contains(&format!("{f}(")), "{f} missing from include/domovoi_tor_pq.h");
    }
    assert!(h.contains(&format!("#define DTOR_ERR_PQ_HANDLE ({ERR_PQ_HANDLE})")));
    assert!(h.contains(&format!("#define DTOR_ERR_PQ_INVALID ({ERR_PQ_INVALID})")));
    // The private key has no type and no size in the ABI.
    assert!(!h.contains("2400"));
}

// ── Build guards (PQ-HYBRID.md 6.2 and 10) ────────────────────────────────

#[test]
fn libcrux_is_pinned_exactly_with_kyber_off() {
    let toml = std::fs::read_to_string(crate_dir().join("Cargo.toml")).unwrap();
    let line = toml.lines().find(|l| l.starts_with("libcrux-ml-kem")).expect("libcrux-ml-kem in Cargo.toml");
    assert!(line.contains("version = \"=0.0.12\""), "{line}");
    assert!(line.contains("default-features = false"), "{line}");
    assert!(line.contains("features = [\"mlkem768\"]"), "{line}");
    assert!(!toml.lines().filter(|l| !l.trim_start().starts_with('#')).any(|l| l.contains("kyber")), "kyber named in Cargo.toml");
    let lock_file = std::fs::read_to_string(crate_dir().join("Cargo.lock")).unwrap();
    let n = lock_file.matches("name = \"libcrux-ml-kem\"").count();
    assert_eq!(n, 1, "one libcrux-ml-kem in Cargo.lock");
    assert!(lock_file.contains("name = \"libcrux-ml-kem\"\nversion = \"0.0.12\""));
}

// ── The shared vector file (domovoi/tests/vectors/pq_hybrid.json) ─────────

/// The file the core, both apps and fh_direct read too (PQ-HYBRID.md 10).
/// Until the core's builder has written it this test only says so; once it
/// exists, every section it has that this library can check is checked.
/// Sections read (each optional): `combiner` (as in our own fixture:
/// label, ss_kem or ss, ck, h, ek, ct, k_i2r, k_r2i, h_pq), `mlkem768`
/// (seed or d+z, ek, and optionally m/encaps_randomness, ct, ss), and
/// `invalid_ek` (hex strings, or objects with `ek`).
#[test]
fn shared_vector_file() {
    let path = crate_dir().join("../../domovoi/tests/vectors/pq_hybrid.json");
    let Ok(text) = std::fs::read_to_string(&path) else {
        eprintln!("skipped: {} isn't there yet", path.display());
        return;
    };
    let v: Value = serde_json::from_str(&text).expect("pq_hybrid.json is JSON");
    let mut checked = 0;
    if let Some(cases) = v["combiner"].as_array() {
        for t in cases {
            check_combiner_case(t);
            checked += 1;
        }
    }
    if let Some(cases) = v["mlkem768"].as_array() {
        let _g = lock(&SERIAL);
        for t in cases {
            let seed = if t.get("seed").is_some() {
                hexs(t, "seed")
            } else {
                let mut s = hexs(t, "d");
                s.extend(hexs(t, "z"));
                s
            };
            let mut ek = [0u8; EK_LEN];
            let h = keygen_from_seed(&arr(&seed), &mut ek).unwrap();
            assert_eq!(ek.to_vec(), hexs(t, "ek"));
            let m = ["m", "encaps_randomness"].iter().find(|k| t.get(**k).is_some()).map(|k| hexs(t, k));
            match (m, t.get("ct").is_some()) {
                (Some(m), true) => {
                    let (ct, ss) = encapsulate(&ek, &arr(&m)).unwrap();
                    assert_eq!(ct.to_vec(), hexs(t, "ct"));
                    let want = if t.get("ss").is_some() { hexs(t, "ss") } else { hexs(t, "ss_kem") };
                    assert_eq!(ss.to_vec(), want);
                    assert_eq!(decapsulate(h, &ct).unwrap().to_vec(), want);
                }
                _ => {
                    free(h);
                }
            }
            checked += 1;
        }
    }
    if let Some(keys) = v["invalid_ek"].as_array() {
        for k in keys {
            let ek = unhex(k.as_str().or_else(|| k["ek"].as_str()).expect("invalid_ek entry"));
            assert!(!validate_ek(&ek));
            assert_eq!(encapsulate(&ek, &[0u8; RAND_LEN]).err(), Some(ERR_PQ_INVALID));
            checked += 1;
        }
    }
    eprintln!("{}: {checked} cases checked", path.display());
}

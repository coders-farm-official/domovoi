# Licences of the models, voices and data Domovoi downloads

Domovoi's own code is [MIT](../LICENSE). Your server, the Android app and
the wake-word trainer also download models, voices and data that are not
Domovoi's. Each one comes from its publisher, under its publisher's
licence. Your server downloads these; Domovoi doesn't ship them. This page
lists each one with its licence, and says what the licence means. The
libraries and fonts that do come with Domovoi are listed after the models,
under "Not downloaded". For the downloads:

- for a **household** running Domovoi at home;
- for a **redistributor**: anyone who passes these files on (a box or a
  USB stick with Domovoi already set up, a mirror) or uses them in a
  business.

This is a summary, not legal advice. The licence text, linked in each row,
is what counts.

## In short

- **Two defaults are not permissive:**
  - the wake words, under **CC BY-NC-SA 4.0** (non-commercial): **Domovoi**
    (`domovoi_v1`, Coders Farm's published model), which a new install's
    rooms are given, and **`hey_jarvis`**, which an older install's rooms
    keep, and which every room wakes on until its server gives it a word;
  - the question-answering model **`llama3.2:3b`**, under the **Llama 3.2
    Community License**.

  Both are fine to use at home. A redistributor should read
  [what the licences mean](#what-the-licences-mean) first. No default with
  a permissive licence exists for either yet.
- **Everything else a server downloads by default** is under MIT or
  Apache-2.0, or is public domain.
- **The rooms' music player, MPD, is GPL-2.0-or-later.** The server
  builds it from the Linux distribution's own package and runs it as a
  separate program, one container per room
  ([below](#programs-the-server-runs-in-their-own-containers)); Domovoi
  only talks to it.
- **AI is optional.** If you leave AI chat and questions out when you set
  up a server, the Llama, Qwen and picture-describing models below are not
  downloaded at all.
- **A wake word you train at home can be shared**, under CC BY-NC-SA 4.0
  (non-commercial) with the notice its **Download** includes; the
  training data below is why
  ([details](../scripts/wake_word/README.md#5-licence-sharing-a-model-trained-here)). Coders Farm's own
  trained models are in a separate repository,
  [domovoi-wake-word-models](https://github.com/coders-farm-official/domovoi-wake-word-models),
  under the same licence.
- **Some models you can pick yourself are not permissive.** `qwen2.5:3b` is
  for non-commercial research or evaluation only. Llama's vision model has
  an EU restriction. Gemma 2 and 3 have Google's own terms. See
  [the Models page's choices](#models-you-pick-on-the-models-page).

The defaults below are pinned by revision or SHA-256 and checked when they
are downloaded. [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md) lists everything
a server fetches and when.

## The server

| What | What it's for | Publisher, and where it comes from | Licence | Downloaded |
|---|---|---|---|---|
| Whisper `small.en` (faster-whisper / CTranslate2) | Speech to text, the CPU default | OpenAI's Whisper, converted by Systran: [`Systran/faster-whisper-small.en`](https://huggingface.co/Systran/faster-whisper-small.en) on Hugging Face | [MIT](https://huggingface.co/Systran/faster-whisper-small.en) | At install |
| Other Whisper sizes (`large-v3`, `distil-large-v3`, `large-v3-turbo`, …) | Speech to text, when you choose one (a GPU box) | Systran, `distil-whisper` and `mobiuslabsgmbh` on Hugging Face | MIT | When chosen on the Models page |
| `llama3.2:3b-instruct-q4_K_M` | Answers questions (both sizes of server) | Meta, from the [Ollama library](https://ollama.com/library/llama3.2) | [Llama 3.2 Community License](https://github.com/meta-llama/llama-models/blob/main/models/llama3_2/LICENSE) and its [acceptable use policy](https://github.com/meta-llama/llama-models/blob/main/models/llama3_2/USE_POLICY.md) | At install |
| `qwen3:4b-instruct-2507-q4_K_M` (smaller servers) or `qwen3:8b-q4_K_M` (22 GB of memory or more) | Turns a command into the right action | Alibaba's Qwen team, from the [Ollama library](https://ollama.com/library/qwen3) | [Apache-2.0](https://huggingface.co/Qwen/Qwen3-8B) | At install |
| `qwen3-vl:2b-instruct-q4_K_M` | Describes pictures in chat | Qwen, from the [Ollama library](https://ollama.com/library/qwen3-vl) | Apache-2.0 | At install |
| 3D-Speaker ERes2Net, English (VoxCeleb), `3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx` | Voice ID: tells the household's voices apart (since 1.3.0) | Alibaba's 3D-Speaker project ([`iic/speech_eres2net_sv_en_voxceleb_16k`](https://www.modelscope.cn/models/iic/speech_eres2net_sv_en_voxceleb_16k) on ModelScope, trained on VoxCeleb2), converted to ONNX by sherpa-onnx, from [its `speaker-recongition-models` release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models). Downloaded first from Coders Farm's unchanged copy ([`domovoi-models` release `eres2net-vox-v1`](https://github.com/coders-farm-official/domovoi-models/releases/tag/eres2net-vox-v1)), then from upstream; pinned by size and SHA-256 | [Apache-2.0](https://github.com/modelscope/3D-Speaker/blob/main/LICENSE), code and weights. (VoxCeleb itself, the recordings it learned from, is CC BY 4.0) | At install, or on the core's first start; never under internet access "never" |
| Piper voices Kristin (the default), Norman and Linda | The house voice | Bryce Beattie, from [`rhasspy/piper-voices`](https://huggingface.co/rhasspy/piper-voices) on Hugging Face | [Public domain](https://brycebeattie.com/files/tts/): trained from scratch on LibriVox and LJ Speech recordings, both public domain | At install |
| Domovoi's published wake word, **Domovoi** (`domovoi_v1.onnx`) | The wake word a new install's rooms are given (the household's wake word, Settings → Voice → Wake words) | Coders Farm, from the [`domovoi-v1` release](https://github.com/coders-farm-official/domovoi-wake-word-models/releases/tag/domovoi-v1) of [domovoi-wake-word-models](https://github.com/coders-farm-official/domovoi-wake-word-models), which never moves. Its model card there names every dataset it was trained on, with their licences | [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/), because of its training data ([below](#the-wake-word-trainer)). Not part of Domovoi, which stays MIT | When a new install starts, or when an admin picks it; never under internet access "never". Satellites, spare computers and phones get it from your server |
| openWakeWord's pre-trained wake words: `hey_jarvis` (an older install's default, and every room's word until its server gives it one), `alexa`, `hey_mycroft`, `hey_rhasspy`, `timer`, `weather` | The wake word on satellites, spare computers and phones in room mode | David Scripka, from [openWakeWord's v0.5.1 release](https://github.com/dscripka/openWakeWord/releases/tag/v0.5.1) on GitHub | [CC BY-NC-SA 4.0](https://github.com/dscripka/openWakeWord#license) | When the satellite media cache is refreshed; a spare computer's installer fetches the ones it needs itself |
| openWakeWord's feature models: `embedding_model`, `melspectrogram` | The front end of every wake word, trained ones included | The same release. The embedding model is Google's speech embedding model | The embedding model: Apache-2.0 (Google's, says openWakeWord). The melspectrogram: no licence of its own; it ships in a release whose pre-trained models are CC BY-NC-SA 4.0 | The same |
| Silero VAD v4 (`silero_vad.onnx`) | Hears where speech starts and stops, on satellites | Silero, from the same openWakeWord release | [MIT](https://github.com/snakers4/silero-vad) | The same |
| OpenCV Zoo **YuNet**, `face_detection_yunet_2023mar.onnx` (232,589 bytes, SHA-256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`) | Finds faces and five landmarks in photos and video frames, if an admin turns faces on (off by default; 1.5.0) | Shiqi Yu and contributors, from the [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet), pinned to commit `48b10fa5`, by size and SHA-256 (the file's Git LFS object id) | [MIT](https://github.com/opencv/opencv_zoo/blob/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet/LICENSE), "Copyright (c) 2020 Shiqi Yu", covering every file in the model's directory, the weights included | Only when an admin turns on "Recognize faces"; never under internet access "never". Never shipped with Domovoi |
| OpenCV Zoo **SFace**, `face_recognition_sface_2021dec.onnx` (38,696,353 bytes, SHA-256 `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79`) | Turns each face into 128 numbers, so the same person's faces can be grouped and named | Yaoyao Zhong (the SFace loss, a MobileFaceNet), converted to ONNX by Chengrui Wang, from the [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface), the same commit; pinned the same way | [Apache-2.0](https://github.com/opencv/opencv_zoo/blob/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface/LICENSE), covering every file in the model's directory, the weights included. **Its model card does not say what faces it was trained on**; the owner accepted that on 2026-11-22. If it ever proves unacceptable, the fallback is dlib's public-domain weights, not InsightFace | The same |
| GeoNames town list: `cities1000.zip` (11,096,946 bytes, SHA-256 `46a35f52226f34dd56b64d57b4e9bb380a8ad06605354f8095ea9cdc561aba2c`), `admin1CodesASCII.txt` (151,571 bytes, `2e4867f5397acb056ea26377601b57af37cb4c81399770225018e9e439e91ad3`) and `countryInfo.txt` (32,112 bytes, `79f8f59ea01cbb40438bf1856dd6c2ff201f03f8fc72d0530b2646aaf603ef04`) | Names the town a photo was taken in, on the server, if an admin turns on "Use photo locations" (off by default; 1.5.0). No position is sent anywhere | [GeoNames](https://www.geonames.org/) (every town over 1,000 people, state and region names, country names), from the Internet Archive's snapshots of GeoNames' daily files (2026-11-07 to 2026-11-17), pinned by size and SHA-256 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): free to use and pass on, crediting GeoNames; the Photos and videos settings card credits it under the switch | Only when an admin turns on "Use photo locations"; never under internet access "never". Never shipped with Domovoi |
| NVIDIA NeMo streaming FastConformer (80 ms, int8) | The fast lane, if you turn it on (off by default) | NVIDIA, converted by sherpa-onnx, from [its `asr-models` release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Only when the fast lane is turned on |

**Face models Domovoi does not use.** InsightFace's pretrained packs
(`buffalo_l`, `antelopev2` and the other ArcFace weights) are for
non-commercial research only, so Domovoi never downloads them, nor
anything built on them. Neither face model is in the repository or an
installer: the server fetches both from the pinned URLs only after an
admin opts in, and a file that doesn't match its size and SHA-256 is never
used. What is stored about faces, and who sees it:
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#faces-and-people).

A Piper voice you set by name, other than these three, comes with its own
licence (the `MODEL_CARD` beside it in `rhasspy/piper-voices`). Several
are research-only or trained on non-commercial data. That's why Domovoi
retired lessac, amy, ryan and the voices fine-tuned from them
(`domovoi/clients/tts.py`).

### Models you pick on the Models page

None of these is downloaded unless you choose it (Settings, Models), or
unless it's the setting's fallback. `qwen2.5:14b` is the tool model a server
uses when nothing else was set.

| Model | Licence |
|---|---|
| `llama3.2:1b` | Llama 3.2 Community License |
| `llama3.2-vision:11b` | Llama 3.2 Community License. Its acceptable use policy doesn't grant the multimodal models to people who live in the European Union, or to companies based there; people who only use a product built on one are exempt |
| `llama3.1:8b` | [Llama 3.1 Community License](https://github.com/meta-llama/llama-models/blob/main/models/llama3_1/LICENSE) |
| `qwen2.5:3b` | [Qwen Research License](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE): non-commercial research or evaluation only |
| `qwen2.5:7b`, `qwen2.5:14b`, `qwen2.5:32b`, `qwen2.5-coder:7b`, `qwen2.5vl:7b`, `qwen3-vl:4b-instruct` | Apache-2.0 |
| `phi3:3.8b` | MIT |
| `mistral:7b` | Apache-2.0 |
| `nomic-embed-text` | Apache-2.0 |
| `gemma4:e2b-it` | [Apache-2.0](https://huggingface.co/google/gemma-4-E2B-it) |
| `gemma2:9b`, `gemma3:12b` | [Gemma Terms of Use](https://ai.google.dev/gemma/terms) and Google's prohibited use policy |

Any other model you pull by name has its own licence: its page in the
[Ollama library](https://ollama.com/library) or on Hugging Face says which.

## The Android app

| What | What it's for | Publisher, and where it comes from | Licence | Downloaded |
|---|---|---|---|---|
| Gemma 4 E2B-it (LiteRT-LM) | The on-device assistant, 64-bit phones only | Google, from [`litert-community/gemma-4-E2B-it-litert-lm`](https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm) on Hugging Face | [Apache-2.0](https://huggingface.co/google/gemma-4-E2B-it) | When you set the assistant up (about 2.6 GB) |
| Moonshine `tiny-en` | Speech to text for the assistant | Moonshine AI, converted by sherpa-onnx, on Hugging Face | [MIT](https://github.com/moonshine-ai/moonshine/blob/main/LICENSE) | With the assistant |
| Moonshine `base-en` | The benchmark only (developer options) | The same | MIT | Only when the benchmark runs it |
| Silero VAD | Hears where speech starts and stops | Silero, from `csukuangfj/vad` on Hugging Face | [MIT](https://github.com/snakers4/silero-vad) | With the assistant |
| Piper voices Kristin, Norman and Linda | The assistant's voice | As on the server | Public domain | One at a time, from Settings, Voice |
| The wake-word models (room mode) | A phone as a room | **Your own server**, not the internet: the openWakeWord files and Domovoi's published wake word above | As above (`hey_jarvis` and `domovoi_v1`: CC BY-NC-SA 4.0). That's why the app doesn't bundle them | When room mode starts, and when the server gives the phone its word |

The app's own parts and libraries, with their licence texts, are in the
app under Settings → About & updates → Open-source licences.

## The Windows install

`DomovoiSetup.exe` downloads two things from their publishers, each
checked against a pinned SHA-256 (`windows/installer/pins.iss`):

| What | Publisher, and where it comes from | Licence |
|---|---|---|
| Ubuntu's official WSL image, which becomes Domovoi's private distro | Canonical, from `releases.ubuntu.com` | Ubuntu's own: mostly free-software licences, GPL ones included. Canonical distributes it; Domovoi doesn't |
| WSL, only when Windows has none or an older one | Microsoft, from [its GitHub releases](https://github.com/microsoft/WSL/releases) | [MIT](https://github.com/microsoft/WSL/blob/master/LICENSE) |

Inside the distro, the server then installs the same things a Linux
server does (the tables above). The installer itself is built with
[Inno Setup](https://jrsoftware.org/isinfo.php), whose setup program is
inside `DomovoiSetup.exe` under the
[Inno Setup License](https://jrsoftware.org/files/is/license.txt)
(permissive).

## Programs the server runs in their own containers

| What | What it's for | Where it comes from | Licence |
|---|---|---|---|
| The fast-transfer helper (`domovoi-fh-direct`) | Faster direct connections between friend houses (1.6.0): built from `domovoi/Dockerfile.fh-direct` only while an admin has fast transfer on | Domovoi's own code (MIT) on Node.js, `upnpc` (miniupnpc) and `natpmpc` (libnatpmp) from the Linux distribution, and the JavaScript modules pinned in `domovoi/fh_direct/package-lock.json`, which the release vendors: `udx-native` (Apache-2.0, carrying libudx), `secret-stream` (Apache-2.0), the libsodium bindings (MIT, carrying libsodium under ISC), [libopus](https://opus-codec.org/) 1.5.2 for calls from away, built by Domovoi from xiph's release (pinned by its SHA-256) to plain WebAssembly (`scripts/dev/fh_direct_opus.sh`; no npm package), and about twenty small support modules, each MIT, ISC or Apache-2.0 | Node.js [MIT](https://github.com/nodejs/node/blob/main/LICENSE); miniupnpc and libnatpmp BSD-3-Clause; libopus [BSD-3-Clause](https://github.com/xiph/opus/blob/main/COPYING), with royalty-free patent licences from its contributors; its notice is in the image at `/opt/fh-direct/THIRD_PARTY_NOTICES.txt` (`domovoi/fh_direct/THIRD_PARTY_NOTICES.txt`); the modules as listed. CI checks every licence in the lockfile |
| The Friend Houses listener (`domovoi-fh-listener`) | Answers friend houses (and phones away) over Tor in its own container, apart from the server (1.5.0; quantum-safe handshakes since 1.6.0) | Domovoi's own code (MIT) on the Linux distribution's Python (Debian trixie-slim, pinned by digest), plus three Python packages pinned by SHA-256 in `domovoi/fh-listener-requirements.txt`: **cryptography** 50.0.2 (its own OpenSSL, which has ML-KEM-768), **cffi** 2.1.0 and **pycparser** 3.0 | Python [PSF-2.0](https://docs.python.org/3/license.html); cryptography Apache-2.0 or BSD-3-Clause (as below); cffi [MIT](https://github.com/python-cffi/cffi/blob/main/LICENSE); pycparser [BSD-3-Clause](https://github.com/eliben/pycparser/blob/main/LICENSE). The licence texts come inside each wheel's `dist-info` |
| MPD (Music Player Daemon) | Each room's music player: one container per room, built from `domovoi/Dockerfile.mpd`. Rooms in a group hear one room's player | The Linux distribution's own `mpd` package, installed when the server builds the image | [GPL-2.0-or-later](https://github.com/MusicPlayerDaemon/MPD/blob/master/COPYING). It runs as a separate program in its own container; Domovoi talks to it over its network protocol and doesn't include or link it |

## Plugins

A plugin, Coders Farm's or anyone else's, may download its own models,
programs or container images (Image generation's engine and models, an
offline library's content). Each comes under its publisher's licence, and
the plugin's own repository lists them; this page covers Domovoi itself.

## The wake-word trainer

Wake-word training is off until you turn it on in Settings. The trainer is a
container your server builds and runs. What it downloads trains **your
household's** model. Because of this data, a model it trains can only be
shared under CC BY-NC-SA 4.0, with the attribution in the
`LICENSE-NOTICE.md` that Settings → Voice → Wake words → **Download**
puts in the zip. A model trained on recordings of your household's voices
is your call to share: it holds learned weights, not the recordings, but
those voices shaped it; **Synthetic voices only** avoids that.

| What | Licence |
|---|---|
| openWakeWord's training code | Apache-2.0 |
| piper-sample-generator's code | MIT |
| Its LibriTTS voice generator (`en-us-libritts-high.pt`), which makes the synthetic clips | No licence of its own stated; trained on LibriTTS ([CC BY 4.0](https://www.openslr.org/60/)) |
| The negative features, ACAV100M (`davidscripka/openwakeword_features`) | CC BY-NC-SA 4.0 (non-commercial, share-alike) |
| The validation features | Include MUSDB18, which is for educational use only |
| MIT's room impulse responses (`davidscripka/MIT_environmental_impulse_responses`) | No licence stated at all |
| The background clips (FMA and FSD50K samples) | Include clips under non-commercial licences |
| LibriSpeech test-clean and test-other (0.68 GB, from [openslr.org/12](https://www.openslr.org/12/)), for the false-wake test only; nothing is trained on it | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): V. Panayotov, G. Chen, D. Povey and S. Khudanpur, "LibriSpeech: an ASR corpus based on public domain audio books", ICASSP 2015. The audio is deleted once it has been turned into openWakeWord features |
| espeak-ng | GPL-3.0. It runs only inside the trainer's image, as a separate program; Domovoi doesn't include or ship it |
| ffmpeg (the Linux distribution's own package), the mutagen library, libsndfile | ffmpeg as the distribution builds it, with its GPL parts turned on; mutagen GPL-2.0-or-later; libsndfile LGPL-2.1-or-later. Like espeak-ng, only inside the trainer's image |
| The image's base, `pytorch/pytorch` with CUDA | PyTorch is BSD-3-Clause; NVIDIA's CUDA and cuDNN libraries are under NVIDIA's own licence |

## Not downloaded: these come with Domovoi

- The text-to-phoneme converter's model is Domovoi's own (MIT). Its
  dictionary is the Carnegie Mellon Pronouncing Dictionary (BSD-2-Clause
  style), and its licence is in `domovoi/phonemizer/data/cmudict/LICENSE`.
- Voice ID's front end (the Kaldi filter bank its model takes) is
  Domovoi's own numpy code (`domovoi/clients/speaker_encoder.py`, MIT).
  Before 1.3.0, voice ID used Resemblyzer's weights (Apache-2.0), from its
  Python package; neither it nor torch is installed any more.
- The wake-word test's voice table
  (`scripts/wake_word/docker/voices.json`): one letter, f or m, for each of
  the voice generator's 904 speakers, and which 100 the test keeps. Taken
  from the speaker table of [LibriTTS-R](https://www.openslr.org/141/)
  (from [LibriTTS](https://www.openslr.org/60/)),
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): Y. Koizumi,
  H. Zen, S. Karita, Y. Ding, K. Yatabe, N. Morioka, M. Bacchiani,
  Y. Zhang, W. Han and A. Bapna (LibriTTS-R); H. Zen, V. Dang, R. Clark,
  Y. Zhang, R. J. Weiss, Y. Jia, Z. Chen and Y. Wu (LibriTTS). Changed: cut
  down to that letter; no names or reader numbers.
- The Windows tray icon's QR code ("Show a code for your phone",
  `windows/tray/Qr.cs`) is adapted from Project Nayuki's
  [QR Code generator library](https://www.nayuki.io/page/qr-code-generator-library)
  (MIT). Its copyright notice and licence text are in that file and inside
  `DomovoiTray.exe`. Nothing else is bundled into the Windows programs:
  they use only .NET Framework 4.8.1, which is part of Windows (and
  `DomovoiSetup.exe` carries Inno Setup's setup program, above).
- **pypdfium2** (reads PDFs in Chat, draws pages for printing): Apache-2.0
  or BSD-3-Clause. Its wheel carries PDFium (BSD-3-Clause and Apache-2.0)
  and the libraries PDFium is built with: FreeType (under the FreeType
  licence), libjpeg-turbo (IJG and BSD), libpng, zlib, Little CMS (MIT),
  OpenJPEG (BSD), ICU (the Unicode licence), Abseil (Apache-2.0) and a few
  smaller permissive ones. Their licence texts come inside the wheel
  (`pypdfium2-*.dist-info/licenses/`). The FreeType licence asks for this
  credit: *Portions of this software are copyright © The FreeType Project
  (www.freetype.org). All rights reserved.*
- **The town list** behind Settings → Household → Home location
  (`domovoi/places/data/cities15000.tsv.gz`): from
  [GeoNames](https://www.geonames.org/) (`cities15000` and
  `admin1CodesASCII`), under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): free to use and
  pass on, crediting GeoNames. Domovoi trims it to names, regions,
  countries, coordinates and populations; `scripts/build_places.py`
  rebuilds it from pinned copies (checked by SHA-256). The Home location
  card credits GeoNames under the field, and a plugin that shows these
  names (`sdk.places`) should too.
- **RapidFuzz** (MIT), **anyascii** (ISC) and **Metaphone** (BSD): the
  library's name matching ("play suicide boys" finds a stylized artist
  name): close spellings, names turned into plain ASCII letters, and
  sounds-alike keys. All three are small Python packages that install with
  Domovoi; their licences come in each package's metadata.
- **ReportLab** (test pages, text and table printouts, scan PDFs): BSD.
- **cryptography** (signs the server's identity and checks signatures,
  the Android app's included; since 1.3.0): Apache-2.0 or BSD-3-Clause.
  Its wheel carries OpenSSL (Apache-2.0) and the Rust crates it is built
  from, under MIT, Apache-2.0 and BSD-3-Clause (self_cell is Apache-2.0 or
  GPL-2.0, taken under Apache-2.0; unicode-ident adds the Unicode licence).
  The licence texts and an SBOM of every crate come inside the wheel
  (`cryptography-*.dist-info/licenses/` and `sboms/`).
- **Away chat's Tor, in both phone apps** (1.5.0): **Arti** 2.9.0
  (`arti-client` 0.49.0), the Tor Project's Tor in Rust, under MIT or
  Apache-2.0, built from this repository's `native/domovoi-tor` crate into
  `libdomovoi_tor.so` (Android) and `DomovoiTor.xcframework` (iPhone). The
  built libraries are the domovoi-models releases `domovoi-tor-arti-0.49.0-pq1-linux1`
  (Android, built on Linux: native/canonical/README.md) and
  `domovoi-tor-arti-0.49.0-pq1` (iPhone);
  each app's build downloads them and stops on any SHA-256 other than the
  one the repository records. About 440 crates are built in, nearly all MIT
  or Apache-2.0; since 1.6.0 that includes Cryspen's **libcrux-ml-kem**
  0.0.12 (ML-KEM-768, FIPS 203, for away chat's hybrid handshake) and its
  libcrux helper crates, all Apache-2.0; ring is Apache-2.0 and ISC, the bundled SQLite is public
  domain (libsqlite3-sys and rusqlite are MIT), Zstandard is BSD-3-Clause
  and BSD-2-Clause, the ICU and Unicode tables are under the Unicode
  licence (Unicode-3.0), and a few smaller crates are ISC, Zlib, BSD or
  CC0-1.0 (notify). Two are outside the usual permissive list, each
  approved by the owner on 2026-11-28: **option-ext** 0.2.0 (MPL-2.0,
  compiled in unmodified; its source is
  [on crates.io](https://crates.io/crates/option-ext/0.2.0)) and
  **async_executors** 0.7.0 (the Unlicense, a public-domain dedication).
  Three permissive licences outside that list were approved by the owner
  on 2026-11-30: **Unicode-3.0** (the ICU crates and unicode-ident),
  **Zlib** (foldhash, slotmap, zlib-rs) and **CC0-1.0** (notify).
  Every crate, with its own licence text, is in
  `android/licences/domovoi-tor/THIRD-PARTY-LICENSES.txt` and
  `ios/licences/notices/domovoi-tor/THIRD-PARTY-LICENSES.txt`, the notices
  each app's open-source licences screen shows.
- **Bouncy Castle** (`bcprov-jdk18on` 1.87, under the Bouncy Castle
  licence, which is the MIT licence): the Android app's away chat
  encryption (the Noise handshake's X25519 and ChaCha20-Poly1305). The
  iPhone app uses Apple's CryptoKit for the same.
- **Calls from away, in both phone apps** (1.6.0): Domovoi's own small
  connection library `native/domovoi-calls` (MIT), built into
  `libdomovoi_calls.so` (Android) and `DomovoiCalls.xcframework` (iPhone)
  as the domovoi-models releases `domovoi-calls-1.0.2-linux1` (Android, built
  on Linux) and `domovoi-calls-1.0.2` (iPhone); each app's build
  downloads it and stops on any SHA-256 other than the one the repository
  records. Built in, each from a pinned git submodule:
  [libsodium](https://github.com/jedisct1/libsodium) at commit 79a59b7a0, 37 commits after the
  1.0.21-RELEASE tag (the commit sodium-native 5.2.2 builds) (ISC),
  [libopus](https://opus-codec.org/) (BSD-3-Clause, with royalty-free
  patent licences from its contributors),
  [libuv](https://github.com/libuv/libuv) 1.51.0 (MIT; its `LICENSE-extra`
  parts are BSD-2-Clause and ISC) and
  [libudx](https://github.com/holepunchto/libudx) (Apache-2.0). Their
  licence texts are in `native/domovoi-calls/THIRD-PARTY-LICENSES.txt`,
  `android/licences/domovoi-calls/` and
  `ios/licences/notices/domovoi-calls/`, which the apps' open-source
  licences screens show.
- **The dashboard's libraries**, served by the server itself so the
  dashboard makes no outside requests (`web/static/vendor/`): React and
  ReactDOM 18.3.1 (MIT), Babel standalone 7.29.0 (MIT), Lucide 1.22.0
  (ISC), marked 12.0.2 (MIT), qrcode-generator 1.4.4
  by Kazuhiko Arase (MIT) and Excalidraw 0.17.6 (MIT; it carries DOMPurify
  3.0.3 under Apache-2.0 or MPL-2.0, used here under Apache-2.0).
- **The Now Playing visualizer's engine**, Butterchurn 3.0.0-beta.5 by
  Jordan Berg (MIT; `web/static/vendor/butterchurn/`), with what its
  bundle carries: eel-wasm (MIT), @assemblyscript/loader (Apache-2.0; its
  licence and NOTICE beside it) and ecma-proposal-math-extensions (MIT).
  Its built-in "clouds2" noise texture, very likely the original
  MilkDrop's and of unstated licence, is replaced by an original one
  generated for Domovoi (the folder's README says how).
- **The visualizer's standard presets** (`web/static/visualizer/presets/`)
  are Domovoi's own, written for it, and MIT like the rest of the code. No
  community MilkDrop preset ships with Domovoi: those are almost all
  shared without a licence (the folder's README says what was checked).
  Presets a household adds are its own business and stay on its server.
- **The Documents editor's libraries** (`web/static/vendor/tiptap`,
  `vendor/yjs`, `vendor/mammoth`), built from exact pinned versions by
  `scripts/vendor/editors/build.mjs`, each folder with a `THIRD-PARTY.json`
  that lists every package inside with its version and licence, and the
  licence texts in `licenses/`: Tiptap 3.33.1 and ProseMirror (MIT; the
  editor), y-tiptap 3.3.0, Yjs 13.6.33, y-protocols 1.0.7, lib0
  0.2.119, y-websocket 3.1.0 and y-indexeddb 9.0.12 (MIT; co-editing),
  markdown-it 14.3.3 and prosemirror-markdown (MIT, with entities under
  BSD-2-Clause; Markdown files), linkifyjs (MIT), and mammoth 1.13.0
  (BSD-2-Clause; opening Word files), which carries jszip 3.10.2 (MIT or
  GPL-3.0, used under MIT; with pako under MIT and Zlib), lop, option and
  dingbat-to-unicode (BSD-2-Clause), and @xmldom/xmldom, underscore,
  xmlbuilder, base64-js, lie, immediate and setimmediate (MIT).
- **The support-session terminal** (`web/static/vendor/xterm/`, 1.5.0):
  xterm.js 5.5.0 (`@xterm/xterm`, MIT) and its fit add-on 0.10.0
  (`@xterm/addon-fit`, MIT), copied from the npm packages, licence texts
  in `licenses/` and versions in `THIRD-PARTY.json`. Loaded only by the
  admin's terminal for a satellite support session.
- **Co-editing** (several people editing one document at once): on the
  server, pycrdt 0.14.10 (MIT), installed with it; in the dashboard and
  the app's editors, the one Yjs bundle in `web/static/vendor/yjs/` listed
  above (Yjs, y-websocket's client provider, y-indexeddb, y-protocols and
  lib0, all MIT).
- **The spreadsheet editor**, Univer 1.2.0 (Apache-2.0; only its
  open-source packages, none of Univer's paid ones), bundled with what it
  carries: React 18.3.1, Radix UI, Floating UI, rxjs, lodash-es,
  decimal.js and smaller MIT, ISC, BSD and Apache-2.0 libraries. Every one,
  with its version and licence text, is listed in
  `web/static/vendor/univer/THIRD-PARTY-NOTICES.txt`; Univer's licence is
  `web/static/vendor/univer/LICENSE`. The bundle is made by
  `scripts/vendor/univer/vendor_univer.py` from pinned versions.
- **The dashboard's fonts**, all under the SIL Open Font License 1.1, each
  with its licence text beside it: Inter and JetBrains Mono (through
  fontsource 5.2.8, in `web/static/vendor/fonts/`), the three fonts
  Excalidraw carries (Virgil, Cascadia Code and Assistant, in
  `web/static/vendor/excalidraw/`), and Vast Shadow (copyright 2011 Sorkin Type Co, SIL Open Font License 1.1), the display
  face (`web/static/fonts/`, also in `docs/design/fonts/`).
- **Liberation Sans and Liberation Serif** 2.1.5 (SIL Open Font License
  1.1), embedded in the PDFs Chat writes. The same files are in the server
  (`domovoi/drafts/fonts/`, with `LICENSE-OFL.txt`) and in the app.
- **The document and sheet editors' fonts**: about 70 families under the
  SIL Open Font License 1.1 or Apache-2.0, each with its licence text
  beside it in `web/static/fonts/<family>/`, listed in the table below.
  An admin can add more from the same open-source collection ("More
  fonts", Settings → Documents → Fonts); the server then downloads that
  family, refusing anything that is not OFL or Apache, and keeps its
  licence file with it.

### The editors' fonts

<!-- fonts:start (written by scripts/vendor/fonts.py) -->
The editors' 73 bundled font families (19.5 MB in `web/static/fonts/`). Each family's folder holds its licence text and a `CHANGES.txt` that says what was done to the files. A family with a Reserved Font Name is only compressed, never cut down, so it keeps its name. Fonts an admin adds with "More fonts" come from the same repository, are checked the same way (OFL or Apache only) and are stored unchanged with their licence file.

| Family | Group | Licence | Reserved name | From |
|---|---|---|---|---|
| Arimo | sans | OFL-1.1 | none | google/fonts ofl/arimo at e7db6ca603fd |
| Atkinson Hyperlegible | sans | OFL-1.1 | none | google/fonts ofl/atkinsonhyperlegible at e7db6ca603fd |
| Carlito | sans | OFL-1.1 | Carlito | google/fonts ofl/carlito at e7db6ca603fd |
| DM Sans | sans | OFL-1.1 | none | google/fonts ofl/dmsans at e7db6ca603fd |
| Figtree | sans | OFL-1.1 | none | google/fonts ofl/figtree at e7db6ca603fd |
| Fira Sans | sans | OFL-1.1 | none | google/fonts ofl/firasans at e7db6ca603fd |
| IBM Plex Sans | sans | OFL-1.1 | Plex | google/fonts ofl/ibmplexsans at e7db6ca603fd |
| Inter | sans | OFL-1.1 | none | google/fonts ofl/inter at e7db6ca603fd |
| Lato | sans | OFL-1.1 | Lato | google/fonts ofl/lato at e7db6ca603fd |
| Lexend | sans | OFL-1.1 | RevReading Lexend | google/fonts ofl/lexend at e7db6ca603fd |
| Liberation Sans | sans | OFL-1.1 | Arimo, Tinos, Cousine, Liberation | Liberation 2.1.5 release (liberation-fonts-ttf-2.1.5.tar.gz) |
| Montserrat | sans | OFL-1.1 | none | google/fonts ofl/montserrat at e7db6ca603fd |
| Noto Sans | sans | OFL-1.1 | none | google/fonts ofl/notosans at e7db6ca603fd |
| Nunito | sans | OFL-1.1 | none | google/fonts ofl/nunito at e7db6ca603fd |
| Open Sans | sans | OFL-1.1 | none | google/fonts ofl/opensans at e7db6ca603fd |
| OpenDyslexic | sans | OFL-1.1 | OpenDyslexic | antijingoist/opendyslexic at 1824da5c0e41 |
| Poppins | sans | OFL-1.1 | none | google/fonts ofl/poppins at e7db6ca603fd |
| PT Sans | sans | OFL-1.1 | PT Sans, ParaType | google/fonts ofl/ptsans at e7db6ca603fd |
| Raleway | sans | OFL-1.1 | Raleway | google/fonts ofl/raleway at e7db6ca603fd |
| Roboto | sans | OFL-1.1 | none | google/fonts ofl/roboto at e7db6ca603fd |
| Source Sans 3 | sans | OFL-1.1 | Source | google/fonts ofl/sourcesans3 at e7db6ca603fd |
| Space Grotesk | sans | OFL-1.1 | none | google/fonts ofl/spacegrotesk at e7db6ca603fd |
| Work Sans | sans | OFL-1.1 | none | google/fonts ofl/worksans at e7db6ca603fd |
| Bitter | serif | OFL-1.1 | Bitter Pro | google/fonts ofl/bitter at e7db6ca603fd |
| Caladea | serif | OFL-1.1 | none | google/fonts ofl/caladea at e7db6ca603fd |
| Cormorant Garamond | serif | OFL-1.1 | none | google/fonts ofl/cormorantgaramond at e7db6ca603fd |
| Crimson Pro | serif | OFL-1.1 | none | google/fonts ofl/crimsonpro at e7db6ca603fd |
| EB Garamond | serif | OFL-1.1 | none | google/fonts ofl/ebgaramond at e7db6ca603fd |
| IBM Plex Serif | serif | OFL-1.1 | Plex | google/fonts ofl/ibmplexserif at e7db6ca603fd |
| Liberation Serif | serif | OFL-1.1 | Arimo, Tinos, Cousine, Liberation | Liberation 2.1.5 release (liberation-fonts-ttf-2.1.5.tar.gz) |
| Libre Baskerville | serif | OFL-1.1 | Libre Baskerville | google/fonts ofl/librebaskerville at e7db6ca603fd |
| Lora | serif | OFL-1.1 | Lora | google/fonts ofl/lora at e7db6ca603fd |
| Merriweather | serif | OFL-1.1 | Merriweather | google/fonts ofl/merriweather at e7db6ca603fd |
| Noto Serif | serif | OFL-1.1 | none | google/fonts ofl/notoserif at e7db6ca603fd |
| Playfair Display | serif | OFL-1.1 | Playfair Display | google/fonts ofl/playfairdisplay at e7db6ca603fd |
| PT Serif | serif | OFL-1.1 | PT Sans, PT Serif, ParaType | google/fonts ofl/ptserif at e7db6ca603fd |
| Roboto Slab | serif | Apache-2.0 | none | google/fonts apache/robotoslab at e7db6ca603fd |
| Source Serif 4 | serif | OFL-1.1 | none | google/fonts ofl/sourceserif4 at e7db6ca603fd |
| Spectral | serif | OFL-1.1 | none | google/fonts ofl/spectral at e7db6ca603fd |
| Courier Prime | mono | OFL-1.1 | none | google/fonts ofl/courierprime at e7db6ca603fd |
| Cousine | mono | OFL-1.1 | none | google/fonts ofl/cousine at e7db6ca603fd |
| Fira Code | mono | OFL-1.1 | none | google/fonts ofl/firacode at e7db6ca603fd |
| IBM Plex Mono | mono | OFL-1.1 | Plex | google/fonts ofl/ibmplexmono at e7db6ca603fd |
| Inconsolata | mono | OFL-1.1 | none | google/fonts ofl/inconsolata at e7db6ca603fd |
| JetBrains Mono | mono | OFL-1.1 | none | google/fonts ofl/jetbrainsmono at e7db6ca603fd |
| Liberation Mono | mono | OFL-1.1 | Arimo, Tinos, Cousine, Liberation | Liberation 2.1.5 release (liberation-fonts-ttf-2.1.5.tar.gz) |
| Roboto Mono | mono | OFL-1.1 | none | google/fonts ofl/robotomono at e7db6ca603fd |
| Source Code Pro | mono | OFL-1.1 | Source | google/fonts ofl/sourcecodepro at e7db6ca603fd |
| Space Mono | mono | OFL-1.1 | none | google/fonts ofl/spacemono at e7db6ca603fd |
| Abril Fatface | display | OFL-1.1 | Abril, Abril Fatface | google/fonts ofl/abrilfatface at e7db6ca603fd |
| Anton | display | OFL-1.1 | none | google/fonts ofl/anton at e7db6ca603fd |
| Bebas Neue | display | OFL-1.1 | none | google/fonts ofl/bebasneue at e7db6ca603fd |
| Bungee | display | OFL-1.1 | none | google/fonts ofl/bungee at e7db6ca603fd |
| Cinzel | display | OFL-1.1 | none | google/fonts ofl/cinzel at e7db6ca603fd |
| Comfortaa | display | OFL-1.1 | Comfortaa | google/fonts ofl/comfortaa at e7db6ca603fd |
| Fredoka | display | OFL-1.1 | none | google/fonts ofl/fredoka at e7db6ca603fd |
| Lobster | display | OFL-1.1 | Lobster | google/fonts ofl/lobster at e7db6ca603fd |
| Oswald | display | OFL-1.1 | none | google/fonts ofl/oswald at e7db6ca603fd |
| Righteous | display | OFL-1.1 | Righteous | google/fonts ofl/righteous at e7db6ca603fd |
| Vast Shadow | display | OFL-1.1 | Vast, Vast Shadow | google/fonts ofl/vastshadow at e7db6ca603fd |
| Amatic SC | handwriting | OFL-1.1 | none | google/fonts ofl/amaticsc at e7db6ca603fd |
| Architects Daughter | handwriting | OFL-1.1 | none | google/fonts ofl/architectsdaughter at e7db6ca603fd |
| Caveat | handwriting | OFL-1.1 | none | google/fonts ofl/caveat at e7db6ca603fd |
| Comic Neue | handwriting | OFL-1.1 | none | google/fonts ofl/comicneue at e7db6ca603fd |
| Dancing Script | handwriting | OFL-1.1 | Dancing Script | google/fonts ofl/dancingscript at e7db6ca603fd |
| Great Vibes | handwriting | OFL-1.1 | none | google/fonts ofl/greatvibes at e7db6ca603fd |
| Indie Flower | handwriting | OFL-1.1 | none | google/fonts ofl/indieflower at e7db6ca603fd |
| Kalam | handwriting | OFL-1.1 | none | google/fonts ofl/kalam at e7db6ca603fd |
| Pacifico | handwriting | OFL-1.1 | none | google/fonts ofl/pacifico at e7db6ca603fd |
| Patrick Hand | handwriting | OFL-1.1 | none | google/fonts ofl/patrickhand at e7db6ca603fd |
| Permanent Marker | handwriting | Apache-2.0 | none | google/fonts apache/permanentmarker at e7db6ca603fd |
| Satisfy | handwriting | Apache-2.0 | none | google/fonts apache/satisfy at e7db6ca603fd |
| Shadows Into Light | handwriting | OFL-1.1 | none | google/fonts ofl/shadowsintolight at e7db6ca603fd |
<!-- fonts:end -->

## What the licences mean

**MIT, ISC, Apache-2.0, BSD-3-Clause, public domain.** Use them at home or in a
business, change them, and pass them on.
- *Household:* nothing to do.
- *Redistributor:* keep the copyright notice and the licence text with the
  files. Apache-2.0 also wants its `NOTICE` file, if there is one, and a
  note on files you changed.

**CC BY-NC-SA 4.0:** openWakeWord's pre-trained wake words, `hey_jarvis`
among them, Domovoi's published wake word (`domovoi_v1`), and the
trainer's ACAV100M features.
- *Household:* personal, non-commercial use is what the licence allows,
  and it's what a home assistant does.
- *Redistributor:* no commercial use, so a box, stick or service that
  you sell can't carry these files. Non-commercial sharing must credit the
  author and use the same licence.
- A model trained from this data inherits these terms: a wake word
  trained at home may be shared non-commercially, under the same licence,
  with the attribution its Download includes. A permissive default for
  Domovoi needs training data that is permissive throughout. It's
  planned, not built.

**Llama 3.2 (and 3.1) Community License:** `llama3.2:3b` and the other
Llama models.
- *Household:* you may use it at home without paying, within Meta's
  acceptable use policy.
- *Redistributor:*
  - include a copy of the licence;
  - show "Built with Llama" where the product is described;
  - pass on the acceptable use policy;
  - start the name of any model you build from it with "Llama".
- A company whose products had more than 700 million monthly active users
  on the Llama 3.2 release date needs Meta's own licence.
- The vision models carry the EU restriction above.

**Qwen Research License:** `qwen2.5:3b` only. It allows non-commercial
research or evaluation, and nothing else without Alibaba Cloud's own
licence. For ordinary use, pick another model.

**Gemma Terms of Use:** `gemma2:9b`, `gemma3:12b`.
- *Household:* you may use them and change them, within Google's
  prohibited use policy.
- *Redistributor:* pass the terms and that policy on to whoever gets the
  files.
- Gemma 4 (`gemma4:e2b-it`, and the phone's assistant) is Apache-2.0
  instead.

**CC BY 4.0:** the fast lane's NVIDIA model, LibriTTS and LibriTTS-R. Use
them for anything, but credit the author (NVIDIA; the corpora's authors) when you
pass them on.

**SIL Open Font License 1.1:** the dashboard's fonts and the Liberation
fonts.
- *Household:* nothing to do.
- *Redistributor:* use, copy and pass the fonts on, in a product you sell
  too, but not the font files on their own for money; keep the copyright
  notice and the licence text with them; a changed font can't keep the
  original name.

**"No licence stated" and "educational use only":** MIT's impulse
responses, and MUSDB18 inside the validation features. Without a licence,
nothing grants you the right to pass them on, and MUSDB18 is for education
only. Both are used only to train a household's own wake word; the files
themselves never leave the trainer. They are why sharing a trained model,
even under CC BY-NC-SA 4.0, stays a judgement call.

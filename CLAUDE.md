# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Mumble-based voice radio system for the Can online flight-sim network: pilots' sim COM1 frequency drives which Mumble channel they sit in, controllers run a stack of frequencies they monitor and transmit on, and server-side ATIS bots broadcast synthesized speech onto their own frequencies. Code comments and all user-facing UI strings are Chinese — keep new strings Chinese to match. **Log messages and logger names are the exception: those are English** (see the Logging section).

Dependencies are pinned in `requirements-voice.txt` (engine and ATIS worker) and `requirements-build.txt` (packaging). Every component has `unittest` tests next to it, and `native/rnnoise/build.ps1` builds the denoiser. The Python parts run directly with `python`; the engine and the ATIS worker are packaged with PyInstaller.

## Components

| Directory | Entry point | Role |
|---|---|---|
| `controller/` | `bridge.py` | **Headless voice engine** for the C# controller clients ([can-audio-client](https://github.com/JianyueLab-Org/can-audio-client) and the radar client [can-controller-client](https://github.com/JianyueLab-Org/can-controller-client)): Mumble connection, audio I/O, RX mixing, RNNoise, mic gain, controller-to-controller intercom (`landline.py`). Speaks JSON Lines over stdin/stdout — protocol in `controller/README.md` |
| `atis-worker/` | `can_mumble_worker.py` | **ATIS voice sender** for the C# desktop ATIS client ([can-atis](https://github.com/JianyueLab-Org/can-atis)): reads one broadcast as 48 kHz mono s16le PCM on stdin, joins `FREQ_xxxxxx`, loops it, reports connection state as JSON lines on stdout — protocol in `atis-worker/README.md` |
| `server/` | `login.py`, `ATIS/mumble.py` | Runs on the Mumble/Murmur host: Ice authenticator + server-side ATIS bot fleet |

**This repository only holds the Python voice parts shared with the C# clients, plus the server.** UI, settings, PTT input and the radio-stack rules (RX/TX/XC coupling, the on-duty transmit gate, primary-frequency choice) live in C#; the engine receives a finished `sync` plan (`controller/syncplan.py`) and just carries it out. The workflows are `server-image.yml` (below) and `ai-code-review.yml`; the C# client repositories package the engine and the ATIS worker.

`mumblecompat.py` exists in `controller/`, `atis-worker/` and `server/ATIS/` and must stay byte-identical (`server/ATIS/test_mumble.py` checks). Changing a command or event in `controller/bridge.py` is a protocol change: update `controller/README.md` and both C# clients together (can-audio-client's `Services/VoiceBridge.cs` and `ViewModels/MainWindowViewModel.Backend.cs`, can-controller-client's `src/RadarClient/Voice/`). Likewise, changing `atis-worker/`'s arguments, stdin format or stdout states means updating `atis-worker/README.md` and can-atis's `Voice/Network/VoiceServerConnection.cs` together.

## Commands

Each entry point finds its sibling modules in its own directory:

```powershell
python controller\bridge.py               # headless engine — spawned by the C# client; reads commands on stdin
python atis-worker\can_mumble_worker.py   # spawned by can-atis; stdin is the PCM broadcast
python server\ATIS\mumble.py              # server-side ATIS manager (needs ffmpeg on PATH)
python server\login.py                    # Murmur Ice authenticator (run on the Mumble host)
cd server; ./start.sh                     # mumble-server and login.py, supervised (see below)
```

`bridge.py` speaks JSON Lines in both directions. `can_mumble_worker.py` reads PCM on stdin and writes
JSON Lines to stdout. There is no interactive GUI in this repository.

**The server ships as a container**: the root `Dockerfile` builds mumble-server plus `login.py`, and `server/start.sh` is its entrypoint (also the documented way to run it on a bare host — `--login` starts only the authenticator). Four things it does that the obvious Dockerfile does not, each of which produced a real failure mode:

- **Public admission requires external authentication from the first bind.** `start.sh` runs `admission.py` before starting Murmur. It writes top-level `forceExternalAuth=true` and rejects unreadable SQLite configuration or any persisted override disabling that setting. Murmur >= 1.5.735 denies new admission before registration, on registration failure, after authenticator loss and after restart. Process supervision restores availability; it is not the authentication boundary. `--login` requires an already guarded Murmur. Registration removes only anonymous preexisting sessions and retains authenticated members, ATIS and administrators. Do not disable this setting or replace it with a readiness check.
- **No secret in the image.** Anything written into a `Dockerfile` stays in the image layers and in `docker history` forever, and the repo's own rule is that a working default is never changed. `start.sh` generates a random Ice secret into `mumble-server.ini` at startup — which is exactly where `serverconf.py` looks third — so nothing needs configuring; the SuperUser password comes only from `MUMBLE_SUPERUSER_PASSWORD` and is set before the server starts (`-supw` opens the database directly). `test_serverconf.py`'s repo scan now covers `Dockerfile`, `*.sh`, `*.yml` and `*.ini` as well as `.py`, since deployment files are where a secret comes back.
- **Ice stays on loopback and 6502 is not published.** The authenticator shares the container, so loopback is enough; publishing it would put an interface guarded by one secret on the public net (and, bound to `127.0.0.1`, the mapping does not even work). The same applies to `fix_acl.py` / `whereami.py` — they must be run with `docker exec` from inside.
- **`/var/lib/mumble-server` must be a volume.** The SuperUser password, registered users and the root ACL that `fix_acl.py` grants all live in that sqlite file. Losing it presents as the `Listen`-permission symptom — controllers hear nothing but their primary frequency — with no visible connection to having replaced the container.

**The server image is built by CI and deployed with compose.** `.github/workflows/server-image.yml` is path-filtered to `server/**`, `Dockerfile`, `.dockerignore` and itself, runs the `server/` and `server/ATIS/` tests, builds `linux/amd64` and smoke-runs the container: it waits for the image's own `HEALTHCHECK` to go `healthy`, then greps the log for `认证器已设置` and `服务器回调已注册`, because `healthy` only proves the port is open and the process is alive. The smoke SuperUser password is `openssl rand`, never a literal. Pull requests stop there. On a push to `main` only, a separate `publish` job pushes `latest` plus `sha-<commit>` to GHCR. **Keep the permission split**: the workflow default is `contents: read`, every checkout sets `persist-credentials: false`, and `publish` is the only job with `packages: write`, because `test` and `image` execute pull-request code. `publish` does not check out or build; it `docker load`s the exact image `image` smoke-tested (a one-day artifact), since a rebuild with a cache miss would push an untested image. Pin `SERVER_IMAGE` to a `sha-` tag to roll back. Compose uses `pull_policy: always`, because a service with both `image:` and `build:` silently builds from source when the image is missing locally; use `--pull never` for a locally built image. The ATIS profile builds locally with `WITH_ATIS=1`. ATIS variables must not use `${VAR:?}` because Compose interpolates inactive profiles too.

**Container health is not admission proof.** Exercise the actual `start.sh` with the stock distro configuration and run `server/smoke_admission.py` against isolated real Murmur, Ice and TLS clients. Verify guest rejection before registration, after authenticator loss and after restarts. No production credentials or endpoints belong in this smoke.

The image detects the ini and Ice slice paths. Build and startup require installed Murmur >= 1.5.735. The base image tag is pinned. The ATIS bot fleet is copied in; its dependencies (`pymumble`, `numpy`, `edge-tts`, `tabulate`, `ffmpeg`, `libopus0`) are installed only with `--build-arg WITH_ATIS=1`.
Image construction makes the distro's blank `database=` explicit as `/var/lib/mumble-server/mumble-server.sqlite` and preserves nonempty operator paths. Bare-host startup requires an explicit database path.

**The Windows executables are built with PyInstaller from the repository root.** The commands are in `controller/README.md` (`can-voice.exe`) and `atis-worker/README.md` (`can-voice-worker.exe`). The C# clients ship them inside their own bundles. There is no `.spec` file in the repo.

Tests need no server, no audio device and no network:

```powershell
python -m unittest discover -s controller -v
python -m unittest discover -s atis-worker -v
cd controller; python -m unittest test_voice.SyncStormTest -v   # one class
cd server; python -m unittest discover -p "test_*.py"
cd server\ATIS; python -m unittest discover -p "test_*.py"
```

Voice tests run the real methods against a fake server and assert the result. Do not assert on source text.

**Logging.** `bridge.py` configures `logging` on stderr at INFO, because stdout carries only the protocol; `print` is redirected to stderr as well. The C# client writes the engine's stderr to its own log file. `can_mumble_worker.py` writes its states to stdout; its stderr goes to can-atis's log. Use `log = logging.getLogger("voice")` per module rather than `print`.

**INFO carries state transitions and one line per conclusion.** Per-event detail (channel listeners, voice targets, radio-stack syncs) is DEBUG.

**Log text is English; UI text stays Chinese.** Log messages and logger names are English:

```
INFO:voice:reconnecting to the voice server (attempt 1/3)
WARNING:voice:3 reconnect attempts after the drop all failed, giving up
```

The dividing line is **where the string ends up**, not which module it lives in. The `message` argument of `_state()` is a UI string that is also echoed into the log, so it goes through `i18n.t()`. The `reject.*` / `denied.*` entries in `controller/i18n.py` are UI strings too. A string that only goes to the log is English. The `print` output of `server/` is Chinese; new log calls there are English.

Environment facts:

- **Use Python 3.12.** PyAudio has no wheel for 3.13+, and building it from source needs PortAudio headers plus MSVC.
- **pymumble 1.6.1 does not work on Python 3.12 out of the box.** Its `connect()` builds the TLS socket with `ssl.wrap_socket()`, which was **removed in 3.12**, and its `except AttributeError` fallback calls *the same removed function* — so the exception escapes, from inside pymumble's own thread. The caller only sees `is_alive() == False` and naturally reports "server rejected the connection", which sends you hunting for a password problem while the TLS handshake never even started (the Murmur log shows a connection opening and closing milliseconds later). `mumblecompat.install()` reinstates a `wrap_socket` built on `SSLContext`. **Every component that speaks Mumble carries a copy and calls it at import**. `CompatPatchTest` in `server/ATIS/test_mumble.py` asserts that the patch took effect and that the copies in `controller/` and `atis-worker/` are byte-identical to the one in `server/ATIS/`. A directory that is absent (the container ships only `server/`) is skipped.
- **The clients run pymumble-udp, not PyPI pymumble.** `requirements-voice.txt` installs `pymumble-udp` from `JianyueLab-Org/pymumble_udp`, pinned to a commit rather than a branch so a push there cannot silently change the next release. It still imports as `pymumble_py3`. Once a UDP ping round-trip succeeds it sends audio over encrypted UDP (OCB2-AES128, keyed by the server's `CryptSetup` over the pinned TLS channel); until then, or if UDP stops answering for 20 s, it uses the TCP tunnel below. `transport_status()` in `controller/voice.py` and `atis-worker/can_mumble_worker.py` reports which one is live and its RTT. Six things that differ from PyPI pymumble:
  - **The distribution name is `pymumble-udp`.** `pymumble @ git+…` is refused by pip because the metadata name differs. Both distributions install into the same `pymumble_py3` directory, so uninstall `pymumble` first in an existing environment.
  - **It builds TLS in its own module-level `_wrap_socket()`**, via `ssl.create_default_context()` with verification switched off, and never reaches `ssl.wrap_socket` on 3.12. So the reinstated `wrap_socket` — where the certificate pin lives — was never called: any server got the member's password, and `install()` still reported the pin as in place. `mumblecompat.patch_tls()` replaces `_wrap_socket` as well, and `tls_pinned()` checks the path pymumble actually takes. Pinned by `PymumbleUdpPinTest` in `controller/test_mumblecompat.py`; rerun it whenever the commit pin moves.
  - **It sends only Mumble 1.5's protobuf audio format.** The server's stricter build and startup floor is 1.5.735 for native fail-closed authentication.
  - **`sound_output` exists only if `set_receive_sound(True)` was called before `start()`** — PyPI 1.6.1 always built it. Every sender here calls it; one that does not gets `None` in pymumble's own thread.
  - **`udp=` is never passed.** The fork defaults to `True`, and PyPI pymumble rejects the keyword.
  - **The server-side ATIS stays on TCP.** `ATISRouter.attach()` sets `udp_enabled = False`: geographic routing relies on the VoiceTarget update and the audio it applies to travelling down one ordered stream, and UDP audio can overtake a TCP control message. The server-side bot fleet still installs PyPI `pymumble`, so `atisrouting.py`, `mumblecompat.py` and `test_atisrouting.py` handle both formats. The desktop ATIS worker uses UDP when it is available.
- **A full send buffer is not a lost connection, but pymumble treats it as one.** This is the "voice drops whenever I transmit" bug, and none of it is the network. PyPI pymumble has **no UDP socket at all** (and pymumble-udp falls back to the same tunnel whenever UDP is not up) — audio is wrapped in a `UDPTUNNEL` message and pushed through the *same* TCP socket as the control channel (`soundoutput.py`, `# encapsulate in tcp tunnel`), so keying the PTT puts ~50 packets/s through the connection that also carries the pings. That socket is set non-blocking in `connect()`, while both send loops guard the C way: `sent = control_socket.send(...)` then `if sent < 0: raise socket.error(...)` — which in Python can never fire, because a full kernel buffer *raises* `BlockingIOError` (`SSLWantWriteError` over TLS). It propagates to `Mumble.run()`'s `except socket.error`, the connection is marked dead, `DISCONNECTED` fires. The real log reads exactly as you would expect from that: every drop 2–3 s **after** pressing PTT, never on a 0.2 s transmission, and every reconnect succeeding on the first attempt — because nothing was ever broken. `mumblecompat.patch_send()` wraps `Mumble.connect` so every connection (**including each reconnect**, which builds a new socket) gets a `_RetryingSocket`: a full buffer waits for the socket to become writable and resumes, and only a stall longer than `SEND_TIMEOUT` (2 s) is reported as a failure. Partial writes are left alone — both pymumble loops already re-send the remainder. Pinned by `SendBufferTest`; sabotaging either half turns it red.
- **pymumble's blocking commands never time out.** `channels.new_channel()` and `users.myself.move_in()` both go through `execute_command(blocking=True)`, whose `lock.acquire()` has no timeout — pymumble's own source says so (`mumble.py:587`, *"TODO: manage a timeout for blocking commands"*). If the command is never processed the calling thread dies there permanently, and the symptom is the *absence* of a log line: the log stops after the channel-creation line with neither success nor error, because the thread never returned from that line. **No component may call those two wrappers.** Build the message yourself — `messages.CreateChannel(0, name, True)` / `messages.MoveCmd(mumble.users.myself_session, channel_id)` — send it with `execute_command(cmd, blocking=False)`, and poll for the result against `CHANNEL_TIMEOUT` (5 s): the channel appearing in the table, and `myself["channel_id"]` actually changing. Never book a move as done just because the command was sent, or the retry loop thinks it succeeded while the user is still where they were. `controller/voice.py` is the reference; `atis-worker/can_mumble_worker.py` and `server/ATIS/mumble.py` have the same shape. The tests fake it with a Mumble stub whose *blocking* entry points never return, so anything that reaches for them hangs and is caught by a `join(timeout=…)`.
- **pymumble's whole loop dies with the thread that constructed it.** `Mumble.__init__` records `self.parent_thread = threading.current_thread()`, and the main loop, including the command-queue drain, runs only while that thread is alive. After it exits, the connection and the channel table still look normal and `mumble.connected` stays at `CONNECTED`, but no queued command is sent. Construct the `Mumble` object on a thread that outlives the connection: the main thread in `bridge.py` and `can_mumble_worker.py`, the broadcaster's own thread in `server/ATIS/mumble.py`.
- **pymumble needs the native `opus` library** (`opuslib` loads it through `ctypes` at import). PyInstaller does not see it, so both packaging commands pass `--add-binary` for `opus.dll`. `controller/opus.dll` and `atis-worker/opus.dll` are the same committed file, and both entry points put their own directory on `PATH`.

Third-party packages: `requirements-voice.txt` lists the engine's and the ATIS worker's (`pymumble-udp`, `PyAudio`, `numpy`), and `requirements-build.txt` adds `pyinstaller`. The server-side ATIS fleet uses PyPI `pymumble`, `numpy`, `edge-tts`, `requests` and `tabulate`. `login.py` uses `requests`, `zeroc-ice` and generated `MumbleServer` slice modules (gitignored, generated from the host's `MumbleServer.ice`).

## Cross-cutting conventions

### Receive playback: device-clock callbacks (`controller/`)

`voice.py` opens its PyAudio output with
`stream_callback=self._playback_callback`. PortAudio requests `frame_count` samples;
the callback consumes the corresponding 48 kHz PCM from each speaker's independent
`rxmix` queue, mixes once and returns exactly `frame_count * 2` bytes (mono int16).
An empty queue returns silence. Do not start `_rx_mix_loop` alongside callback
output, and never call `stream.write()` on a callback stream. The old timer-loop
method remains only for legacy tests; it is not the active playback path.

The callback must not log, perform network I/O, or acquire the output
stream lock. `stop_stream()` / `close()` wait for callbacks, so taking the same
lock inside the callback would deadlock device changes or shutdown. It uses only
the short receive-queue lock. Output stops before PyAudio is terminated.

`rxmix` preserves long packet tails and joins short packets; network packets are
not necessarily 20 ms. Its input is always decoded 48 kHz PCM. On fallback device
rates the callback rescales its request and resamples to the exact device count.
Do not reinstate packet-count queues or shortest-packet truncation.

`controller/test_playback.py` covers variable callback sizes, silence, fallback
rates and ten minutes of simulated two-speaker audio.

**Text for the C# client goes through `i18n.t()`.** `controller/i18n.py` holds it; `test_i18n.py` enforces these rules:

- Every key has both `zh` and `en`.
- `voice.py` passes no hardcoded Chinese to `_state()`.
- Placeholders match across languages, and they are **named** (`{who}`), never positional.

`t(key, /, **kwargs)` takes the key as positional-only, so a string may contain a `{key}` placeholder. Look strings up at call time, never in a module-level dict or a default argument: those freeze the language that was current at import.

**Frequency → channel name.** The one contract every component shares:

```python
freq_value = int(round(float(frequency_mhz) * 1000))     # 125.400 -> 125400
channel_name = f"FREQ_{str(freq_value).zfill(6)}"        # -> "FREQ_125400"
```

A missing channel is created at the Mumble root as `temporary=True`, then joined — via the non-blocking `CreateChannel` / `MoveCmd` path described above, never `new_channel()` / `move_in()`. The engine creates only its primary channel (see *Only the primary frequency may create its channel*). Changing this formula breaks pilot/controller/ATIS interop simultaneously.

**Joining a channel is not a fact you can remember.** The engine and the server-side ATIS fleet connect with `reconnect=True`, and after pymumble reconnects the server puts the user back in **root**. Compare against the server (`myself["channel_id"]`), not against local bookkeeping. `voice.py` clears its channel, listener and voice-target caches and syncs again (`_resync_after_reconnect`); `server/ATIS/mumble.py` checks `_in_expected_channel()` before every broadcast cycle. `atis-worker/` connects with `reconnect=False` and exits when the connection drops.

**A channel *id* is not a fact you can remember either, and this one doesn't need a reconnect.** `FREQ_*` channels are `temporary=True`, so the server destroys one the moment its last occupant leaves. A `MoveCmd` to a dead id is neither obeyed nor refused, and audio sent to a `VoiceTarget` with a dead id is dropped. `_resolve_channel` re-checks the server's channel table on every call — a local dict lookup, no round trip — and `_forget_channel` removes the dead id from `_channel_to_khz` and `_listening`. Pinned by `TemporaryChannelRemovedTest`.

**The engine's reconnect is bounded: three attempts, then it goes offline.** After a session has been **established**, a drop gets at most `RECONNECT_LIMIT = 3` reconnect attempts; if all three fail the engine releases the connection and reports `offline`. A *first* connection that is not established within `CONNECT_TIMEOUT` is aborted. `reconnecting` means the link is still alive; `offline` means it is gone. Being kicked by the server also ends in `offline`, with no reconnect (`mark_kicked`, pinned by `test_kick.py`): the account signed in elsewhere, and reconnecting would kick the other session.

Failed logins are rate-limited **per CAN ID** by can-api, so an unbounded reconnect loop with a bad password locks that account out of voice.

Three implementation facts, all of which the obvious approach gets wrong:

- **Count in `connect()`, not in the `DISCONNECTED` callback.** pymumble's `run()` (`mumble.py:120-143`) fires `DISCONNECTED` once per *lost* connection and then retries silently — the `connect() >= FAILED` branch does `sleep + continue` with no callback at all. Counting callbacks therefore counts drops, not attempts: a server that stays down fires exactly one callback and then retries until the process exits. The `BoundedReconnect` mixin hooks `connect()` and decides **before** dialling, so both failure modes (socket failure and auth rejection) pass through one gate and no fourth attempt happens.
- **`connect()` returning successfully does not mean you are connected.** It returns `AUTHENTICATING`, not `CONNECTED` — it only builds the TLS socket and sends `Authenticate`. A wrong password returns the same value and dies later in `loop()`. Resetting the counter on that return value re-creates the infinite loop, aimed straight at the per-account rate limit. The counter is reset **only** from the `CONNECTED` callback (ServerSync) via `_session_established()`.
- **The mixin is composed at call time (`bounded_mumble()`), not written as a module-level class**, so the tests can pass a fake base.

`_connection_monitor` checks `gave_up` first, before the ping-timeout logic. Pinned by `ReconnectLimitTest` in `controller/test_voice.py`. `server/ATIS/mumble.py` has no limit once its first login has succeeded: it is a server-side daemon.

**Releasing the voice resources on a failed connect is not optional.** `VoiceClient.connect()` must run `_abort_connect()` on every failure path. Leaving PyAudio open keeps the microphone, so the *next* attempt fails to open the audio device; leaving the `reconnect=True` Mumble object alive leaves a zombie retrying forever against the per-account rate limit.

**ATIS username encoding.** ATIS bots log in as `{cid}_atis{freq6}_{callsign}`, e.g. `1005_atis128800_RJTT_ATIS`. `server/login.py` authenticates the CID upstream. Callsigns are `ICAO_ATIS`, `ICAO_D_ATIS`, or `ICAO_A_ATIS`. Murmur IDs are `1000000000 + base36(ICAO) * 3 + type`, where combined/departure/arrival use 0/1/2. Numeric accounts cannot use that reserved range. Legacy `{cid}_atis{freq6}` logins keep their frequency IDs. Deploy the authenticator before updated broadcasters. Frequency `199.998` is skipped.

Three things that derivation gets wrong if you rewrite it by hand:

- **`authenticate` and `nameToId` must give the same answer**, so both go through `user_id_for()`. They used to be written separately, and `nameToId`'s bare `int(name)` threw on every ATIS name and fell through to `-2` while `authenticate` said `118000`. Nothing reports that: `setACL` accepts a name-based entry and the permission lands on a user that does not exist. Pinned by `UserIdAgreementTest`.
- **The regex must be anchored at the end.** The old `^.*_atis\d{6}` matched `1000_atis1180001` too, and the id came from `split("_atis")[1]` — seven digits, a user id belonging to no frequency and no member. Such a name now falls through to the plain-account path, `int()` raises, and the login is refused.
- **`idToName` returns the numeric ID.** Station IDs omit the operating CID and frequency, so they cannot reconstruct a complete login name. Legacy frequency IDs retain their old ambiguity.

**The server-side bot fleet has no shortcut.** `server/ATIS/mumble.py` logs in as `{ATIS_CID}_atis{freq6}_{callsign}`, with CID defaulting to `900`. The account must exist upstream, its password must match, and its rating must be at least 1. `_wait_until_connected()` requires the Mumble connection to reach `CONNECTED` before joining its channel.

**Authentication → CAN public API.** `server/login.py` submits `{cid, password}` to `/api/v1/public/auth`. Members and ATIS operating accounts use the same upstream check. Numeric member names use their numeric CID as the Murmur ID, except the reserved station-ID range. Audit existing CIDs in `1000000000–1005038847` before deploying this authenticator.

**`-2` (fallthrough) is not "let it through, something downstream will check" — it is the whole check, and returning it for an unknown name admits that name.** It means *"this user is not mine, use your own account database"*, and Murmur only refuses an unregistered guest when `serverpassword` is non-empty. This deployment has never set one. Meanwhile `fix_acl.py` grants Enter/Speak/Whisper/Listen/MakeTempChannel to the **`all`** group by design — and in Mumble `all` *includes unauthenticated users* (the group that excludes them is `auth`). So `authenticate()` returning `-2` for every name `user_id_for()` could not parse meant **username `guest` plus any password reached every `FREQ_*` channel with full transmit and receive, without `verify()` ever being called.** The reason the fallthrough existed is real — `SuperUser` must be able to log in, or the server's own admin entry is locked out by this authenticator — but that needs one name, not the entire complement. `MURMUR_LOCAL_ACCOUNTS` is that list, matched **exactly**: case variants, padding and affixes are not `SuperUser`, and Mumble's `SuperUser` cannot be renamed, so there is no reason to loosen it. Everything else is `AUTH_FAILED`, and is refused without spending an upstream request. Pinned by `test_a_name_this_authenticator_does_not_own_is_refused` and `test_only_the_exact_superuser_name_falls_through`.

`nameToId` still answers `-2` for a name it does not recognise, and that is correct — it is a lookup, not an admission decision, and `-2` there only means "I don't know this name".

Kicking the previous session of the same name needs **two** Ice objects registered, which is easy to get wrong: `userConnected`/`userDisconnected` belong to `ServerCallback`, not `ServerAuthenticator`, so `setAuthenticator()` alone leaves `online_users` permanently empty and nothing is ever kicked. `main()` registers a `ServerCallbackI` via `addCallback()` as well, and `reconcile_existing_sessions()` seeds `online_users` from `getUsers()` for authenticated users already connected and kicks anonymous ones. All Ice calls carry the `{"secret": …}` context — a call without it raises `InvalidSecretException`.

**Mumble 1.5 renamed the Ice slice module** from `Murmur` to `MumbleServer`; the interfaces themselves are unchanged (signatures checked against `v1.5.735/src/murmur/MumbleServer.ice`). `login.py` imports `MumbleServer` and falls back to `Murmur`, so it runs on either. Regenerate the bindings on the host with `slice2py /usr/share/mumble-server/MumbleServer.ice` — the generated package is gitignored. On Debian 13 the config lives at `/etc/mumble/mumble-server.ini`. The Mumble host is `audio.ceruleanavi.net`. It is hardcoded in `server/ATIS/mumble.py` and as `PINNED_HOST` in `mumblecompat.py`; the engine and the ATIS worker receive the host from their C# client.

**Audio path.** Mono `paInt16`, 20 ms input frames. `voice.py` probes the input and output device separately (`_find_rate`): `[48000, 44100, 32000, 24000, 16000]`, then the device's own default rate, at connect and on every device change. pymumble sends and receives 48 kHz PCM; `voice.py` resamples when a device runs at another rate.

**Microphone chain.** `_process_mic()` runs resampling to 48 kHz → `Denoiser.process()` (RNNoise, pass-through when the library is missing) → `micgain.apply_gain()` = × calibrated baseline × session multiplier → limiter (−1 dBFS). The C# client stores the baseline and sends it with the multiplier and the denoise switch in the `audio` command.

**`rnnoise.dll` is built, not committed.** `native/rnnoise/build.ps1` builds it from xiph's v0.2 tarball (SHA-256 pinned). It is loaded through ctypes, so PyInstaller cannot see it; pass it with `--add-binary` as in `controller/README.md`.

**RX indication.** `rx` events start in the `PYMUMBLE_CLBK_SOUNDRECEIVED` callback and end after 0.5 s without audio (`RX_TIMEOUT`).

**Diagnosing a refused connection.** pymumble raises `ConnectionRejectedError(mess.reason)` on a server `Reject` — dropping the `type` field, which says *why*, and which Murmur often fills in while leaving `reason` empty. `RejectAwareMumble` in `controller/voice.py` parses the `Reject` message in `dispatch_control_message` before handing it on and keeps `reject_type`. The types are used directly as i18n keys (`reject.WrongUserPW` and friends; `REJECT_TYPES` lists the ones that have wording). `AuthenticatorFail` ("服务端暂时验不了账号") is not a password error: `login.py` returned `-3` because the credential check upstream gave no usable answer.

**Threading.** pymumble callbacks fire on the library thread. They must not block; `bridge.py`'s `emit()` takes a lock, so any thread may emit an event.

**ATIS text processing.** `server/ATIS/process.py` expands digits into radio readback (Chinese `幺两拐洞`, English `niner`/`zero`) and turns a lone uppercase letter into its NATO word. The server-side fleet splits the upstream `text_atis` on `|` into English|Chinese. It checks the channel for other speakers and pauses rather than talk over traffic.

## The engine's radio stack

The C# clients own the radio stack and its coupling rules. Each `sync` command carries the result, with TX ⊆ RX and XC ⊆ TX. `syncplan.py` parses it, and `voice.py` owns the Mumble side.

**How one Mumble connection covers several frequencies.** A Mumble user can only *be* in one channel, so `voice.py` uses two mechanisms and both need raw protobuf because pymumble does not wrap them:

- **RX** → `UserState.listening_channel_add/remove` (Mumble 1.4 channel listeners), sent via `send_message(PYMUMBLE_MSG_TYPES_USERSTATE, …)`. pymumble's `ModUserState` only forwards a fixed set of fields and drops these.
- **TX** → a `VoiceTarget` carrying **all** TX channels at once. `sound_output.set_whisper()` cannot do this: for `id == 1` pymumble copies only `targets[0]`, so multi-channel transmit has to build the message directly.

**Two client-visible errors are really the same server ACL gap.** Mumble's default root ACL does not necessarily carry everything this system needs, and in both cases the client's symptom points somewhere unhelpful:

| Symptom | Missing permission | What the user sees |
|---|---|---|
| 管制端 "没有权限（频道监听需要 Listen 权限）" | `Listen` `0x800` | Silence on every frequency except the joined one |
| Desktop ATIS "无法创建语音频道" | `MakeTempChannel` `0x400` | Looks like a voice failure; the server refused to create the channel |

`Listen` is the one that bites hardest: **Mumble 1.4 added it, so a server upgraded from 1.2/1.3 keeps an old root ACL without it**. Frequency channels are temporary children of root and inherit its ACL, so granting once on root covers all of them:

```powershell
python server\fix_acl.py                  # 只看，不改
python server\fix_acl.py --apply          # 授给 all（历史行为，默认）
python server\fix_acl.py --group auth     # 预览迁移：授给 auth 并从 all 收回
```

Run it on the Mumble host (Ice only listens on `127.0.0.1`). It prints the root ACL with every permission bit spelled out, reports which of `REQUIRED` are missing and what each one breaks, ORs them into the `all` group entry that applies to subchannels, and reads back to confirm rather than trusting that `setACL` didn't throw. Bit values come from mumble's `src/ACL.h`.

If the permissions are all present and radios are still silent, the cause is the `listenersperuser` / `listenersperchannel` caps in `mumble-server.ini` instead — the `PERMISSIONDENIED` callback in `controller/voice.py` distinguishes those cases by denial type.

`getACL` returns inherited ACLs too and those are read-only; the script filters them before `setACL`. Root has none, but don't rely on that if you adapt it for another channel.

**Which group holds those bits is a security decision, and the default is the historical one.** Mumble's `all` group **includes unauthenticated users** — the group that excludes them is `auth`. Granting the voice permissions to `all` is only safe because `login.py` refuses every name it does not own (see `MURMUR_LOCAL_ACCOUNTS` above); it is one gate, not two. `--group auth` performs the migration, and it is genuinely two steps — grant to `auth` **and** strip the same bits from `all`, since leaving `all`'s copy in place achieves nothing. The script creates the `auth` entry if none exists and inserts it ahead of `all`, because Mumble evaluates ACLs in order and a later entry overrides an earlier one. Run the dry run on the host and read it before applying: the migration is correct only if every legitimate connection is authenticated, which for this repo means members (numeric CAN ID), ATIS bots (`{cid}_atis{freq6}`) and SuperUser — all of them are. Anything connecting as a guest would silently lose the ability to hear or speak. `test_fix_acl.py` covers the selection and construction logic; the Ice round trip is not testable off-host.

**`sync()` is expensive, so a burst of stack changes must collapse — not queue.** `bridge.py` starts a thread per `sync` command, and one round can wait for several `CHANNEL_TIMEOUT`s. Pinned by `SyncStormTest`:

- **At most one round waits.** It reads the newest plan; further calls return immediately. `_resync_after_reconnect` invalidates the caches *before* calling `sync`, so whichever round runs next is a full re-push; `test_a_reconnect_resync_is_not_swallowed` pins it.
- **One frequency, one resolve per round.** TX ⊆ RX and XC ⊆ TX, so resolving in each of the three loops would repeat the work.
- **A refused create must not burn the timeout.** `_wait_for_channel` returns as soon as `_denial` is set. That wait happens inside `_sync_lock`, so it holds up the queued round.
- **A move into a channel that died gets one re-resolve.** `FREQ_*` channels are temporary, so between resolving an id and the server processing the `MoveCmd` the channel can be gone — and Murmur **neither obeys nor complains** about a move into a dead id. `_join_frequency` re-resolves by name and tries once more instead of losing the whole round.

**Only the primary frequency may create its channel; listen-only frequencies wait for someone else to open it.** Murmur moves whoever creates a temporary channel straight into it, so creating a channel just to listen to it means leaving it again for the primary — at which point it is empty and destroyed. `_sync` therefore resolves every RX/TX/XC frequency with `create=False` and creates only the primary candidate it is about to join. `PYMUMBLE_CLBK_CHANNELCREATED` kicks a sync when someone opens a frequency in the stack, and `PYMUMBLE_CLBK_CHANNELREMOVED` drops the id from `_listening` — Murmur reuses the lowest free id, so a recreated channel usually comes back under the same number and the listener diff would otherwise think it was already registered. Pinned by `ListenOnlyChannelTest`, whose fake server sets `move_creator` to reproduce Murmur's move-on-create.

The engine still **joins** the primary frequency's channel rather than sitting in root. If the server is Mumble 1.3, the listener message is silently ignored, and the primary frequency still works. `listeners_confirmed` becomes true once audio arrives through a listened channel. `_rx_channel` assigns incoming audio to a frequency from the packet's delivery context (`soundchunk.target`), not only from the speaker's channel: a controller transmits to other frequencies through a `VoiceTarget` without leaving their own.

## ATIS voice

**The desktop ATIS worker** (`atis-worker/`) runs one process per broadcast and logs in as `{cid}_atis{freq6}_{callsign}`. It joins the frequency channel and loops the PCM it was given as normal channel speech. can-atis owns the templates, METAR, FSD connection and speech synthesis.

### Geographic ATIS (server-side fleet)

`server/ATIS/atisrouting.py` selects the receivers of each server-side broadcast. Ordinary `FREQ_*` radio traffic and the desktop ATIS worker are not filtered.
Each process shares one reference-counted FSD feed reader per URL, polling every 5 seconds.
Feed age is limited to 20 seconds; position age to 90 seconds; future clock skew to 5 seconds.
Pilot coordinates require `pilots[].position_time`. Generic `send_time` is not a pilot-coordinate fallback.
Controllers and ATIS stations use `send_time`.
Station identity is an exact callsign and frequency match in `atis[]`; live coordinates include station overrides.
Numeric receivers require exactly one matching pilot/controller entry, including positioned FSD observers.
Missing, invalid, stale, or ambiguous positions receive no ATIS. Pure voice observers receive no ATIS.
The default radius is 100 NM.
Daemon settings are `ATIS_RANGE_NM` and `ATIS_DATAFEED_URL`, or `atis_range_nm` and `atis_datafeed_url` in `server/server_secrets.json`.
Environment settings override the file. Defaults are 100 NM and `https://data.ceruleanavi.net/v1/data.json`.
Nonfinite or nonpositive daemon radii are rejected. Compose passes both settings to its ATIS service.
Recipients must be joined to, or listening to, the station frequency. Nearby ATIS peers are quiet listeners.
Quiet detection drains received audio and ignores distant or unknown senders.
ATIS uses nonzero VoiceTarget 2 only. Receiver additions update the target without clearing audio or restarting the cycle.
Receiver removals clear buffered tails but preserve the cycle; reconnects and disable invalidate it.
With no eligible listeners, valid station/feed broadcasts advance at real-time speed without sending PCM, so new listeners join mid-script.
Raw UserState listener deltas accumulate per session and reset on reconnect, user removal, and channel deletion.
Target registration and audio send run on the Mumble thread under the same gate as PCM enqueue.
Controller clients play ATIS but never cross-couple it. Ordinary radio cross-coupling is unchanged.
Deploy the station-identity authenticator and FSD `position_time` field before the updated broadcasters.
Update controller clients before relying on geographic isolation when cross-coupling is enabled.
Inherited Mumble Whisper permission must cover root and all frequency channels.
Release verification includes live Murmur/EuroScope listener, whisper-ACL, reconnect, and cross-coupling checks.

**One connection, one output queue — the rule that keeps audio on the right frequency.** `sound_output.target` is a single mutable field shared by PTT and cross-couple, and a `VoiceTarget` id is a server-side registration that gets *overwritten* when reprogrammed. Both of those bit us: reusing one id meant a cross-couple forward silently retargeted the controller's next PTT. The invariants now, pinned by `test_voice.py`:

- PTT owns id `1`; the intercom owns id `2` (`LINE_TARGET_ID`); each cross-coupled frequency gets its own id from `XC_TARGET_BASE`, programmed once in `sync()`. Forwarding switches the id, it never reprograms one.
- `_audio_lock` guards every `target =` / `add_sound()` pair.
- Cross-couple **does not forward while transmitting** — two streams into one queue interleave into garbage, and the controller's own voice is what matters.
- `start_transmit()` joins the previous transmit thread first; otherwise the old thread's exit resets `target` to 0 *after* the new one started talking.

**XC (cross-couple)** is implemented in `_forward_cross_couple`: audio received on one XC frequency is re-sent to the other XC frequencies by switching to that source's voice target. The target is reset to `0` in a `finally` block. ATIS audio and packet-loss concealment audio are not forwarded.

## Related repositories

| Repo | Role |
|---|---|
| can-api | Accounts and the credential check. Owns the MySQL schema |
| can-fsd | FSD daemon and the live datafeed |
| can-audio-client, can-controller-client | C# clients that spawn `controller/bridge.py` |
| can-atis | C# client that spawns `atis-worker/can_mumble_worker.py` |

**Authentication → can-api.** `server/login.py` POSTs `{cid, password}` to `https://api.ceruleanavi.net/api/v1/public/auth`, implemented in can-api's `internal/api/public.go`. The route also rejects `rating < 1`. It answers 400 for a refusal and 429 when throttled; `login.py` reports 403, 429 and 5xx as a temporary failure, not a wrong password. The Mumble username is the numeric CAN ID. There is no bypass account.

**No secret belongs in the tree.** `server/serverconf.py` reads secrets from environment variables or gitignored `server/server_secrets.json`; the Ice secret may also come from the Murmur configuration. There is no fallback password. The ATIS fleet requires `ATIS_PASSWORD` and authenticates its operating CID upstream.

**ATIS datafeed → can-fsd.** `server/ATIS/atisrouting.py` polls `https://data.ceruleanavi.net/v1/data.json` (`ATIS_DATAFEED_URL`), and `server/ATIS/mumble.py` speaks the `atis[]` entries whose frequency is within 118.000–136.975 MHz. It consumes `atis[].callsign`, `.frequency` and `.text_atis`; can-fsd guarantees that `text_atis` is a JSON array, never null. `frequency` is a full MHz string (`"128.500"`), and **`199.998` means "no frequency set"** — never build a `FREQ_*` channel from it. Splitting `text_atis` on `|` into English|Chinese is a convention of *this* repo, not of the datafeed.

**Nothing in this repository speaks FSD.** The engine speaks **only** Mumble. A controller's presence on the network comes from their ATC client. Keep it that way: an FSD login from `controller/` would imply a roster check the voice server does not have.

No authorisation is shared: can-fsd checks the `division` roster before a controller may staff a position, but the voice server has no equivalent — any account that authenticates can join any `FREQ_*` channel.

## Voice server certificate

**The voice server's certificate is pinned by SHA-256 fingerprint.** `mumblecompat.py` used to
build its TLS context with `check_hostname = False` and `verify_mode = CERT_NONE`, justified in the
docstring by the fact that the official Mumble client authenticates a server *by fingerprint*
rather than by CA chain — but no fingerprint check existed here, and pymumble does none either, so
neither half of that argument held. The password on that socket is the member's **website**
password (can-api's `VerifyNetworkCredential` accepts it against either column), so anyone able to
sit in the middle got the whole account.

The check has to go where it now is and nowhere else. pymumble 1.6.1 **wraps before it connects**
(`mumble.py`'s `connect`): `ssl.wrap_socket(std_sock, …)` on an unconnected socket, then
`control_socket.connect(...)` — which is where the handshake happens — and only *then* the
`Version` and `Authenticate` messages. So `_PinnedSSLSocket` overrides the socket's `connect()`
and verifies before returning, which is the one point after the handshake and before the
credential. Wrapping `Mumble.connect` from outside is too late: the password has already gone.
It is an `ssl.SSLSocket` subclass installed via `SSLContext.sslsocket_class`, not a proxy, because
pymumble's main loop `select`s on it and `_RetryingSocket` wraps it again.

`CertificatePinError` is **deliberately not an `OSError`**: pymumble's `connect()` catches
`socket.error` around exactly that region, so an `OSError` would be swallowed into a plain
"connection failed" and then retried three times by `BoundedReconnect` — a man in the middle
retried three times is still a man in the middle, only now the log reads like a flaky network.

Two operational facts follow, and the first one can strand every client at once:

- **Murmur's certificate lives in `/var/lib/mumble-server`.** Lose that volume and the server
  self-signs a new one, at which point every shipped client refuses to connect and there is no
  remote fix. `PINNED_FINGERPRINTS` is a tuple so a rotation can ship **both** fingerprints, wait
  for people to update, and only then drop the old one.
- `CAN_MUMBLE_FINGERPRINTS` (comma or space separated, colons and case tolerated) replaces the
  built-in list — the escape hatch for that rotation and for self-hosted servers. An **empty**
  value means "not set", not "no pinning", or the variable would itself be a bypass switch.

Only `audio.ceruleanavi.net` is enforced. The host comes from the C# client, and any other host gets
its fingerprint logged at INFO instead. To read the live server's fingerprint:
`openssl s_client -connect audio.ceruleanavi.net:64738 </dev/null | openssl x509 -noout -fingerprint -sha256`.

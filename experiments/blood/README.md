# Blood experiment: ztoscoru module guard

Status: isolated experiment, not wired into the image or `services/system/Makefile`.

Blood 0.0.25 was used to prototype two pure pieces of
[`services/system/coru/ztoscoru.c`](../../services/system/coru/ztoscoru.c):

1. `coru-model/model.blood` models the module crash-loop guard: the
   `/var/lib/ztoscoru/<id>.loading` strike mark, the one-retry rule, the
   two-strike hold, clean refusal, stop-during-settle, external driver
   removal, and `ztoscoru retry NAME`.
2. `coru-model/components.blood` ported the
   `/etc/ztoscoru/components` parser (`kind|id|argument|title`, comments,
   blank lines, defaults, extra pipes).

## Results

- `blood test` — 9/9 tests pass (4 native, 5 cached on rerun).
- `verify` model checker proves every reachable state of the sound model
  satisfies the safety invariants (11 states, 38 edges), including:
  - at most two strikes are ever stored;
  - a load in progress always has a mark;
  - `Held` requires two strikes unless `retry` cleared the mark;
  - a loaded, OK, failed or absent module has the expected mark/state.
- Mutation gate: three planted regressions (`hold after one strike`, `no mark
  while loading`, `ignore already-loaded module`) are each proved violated by
  the same model checker, with witnesses.
- Concrete path tests cover two crashes during settle → held → retry → restart,
  clean refusal and stop-during-settle not leaving strikes, successful load and
  vanished driver, and a stale mark cleared when the module is already loaded.
- `verify.property` runs 500 random action walks (seed 17) and checks the
  invariants after every accepted transition.
- `blood check` and `blood lint` are clean.
- Host-side probes (not checked in): a plain Blood binary built for
  `linux-arm64` (AArch64 ELF, ~72 KiB stripped with `BLOOD_CPU=generic`); an
  `@export` Blood `staticlib` linked into a small C harness and ran on x86-64,
  and the same staticlib cross-built for `linux-arm64`.
- `verify` itself is a normal pinned package dependency (`pkg/verify` at the
  `v0.0.25` tag); the workspace `package.lock` records its commit and hash.

## Performance measurements

Measured on the x86-64 experiment host: Blood 0.0.25 release build, C via
`zig cc -O3 -s` (Clang 21). The state-machine benchmark runs the same
transition rules in both languages and checks that the checksum matches.

| Measurement | Blood | C | Difference |
|---|---:|---:|---|
| 50M state-machine steps | ~180–190 ms | ~145–158 ms | Blood ~1.2–1.3× slower |
| Per state transition | ~3.6–3.8 ns | ~2.9–3.2 ns | ~20–30% slower |
| Parse 10-line components list ×100k | ~222 ms | ~235–240 ms | effectively tied |
| Hello binary, x86-64 stripped | 101 KiB | ~3.2 KiB | Blood ~30× larger |
| Hello binary, ARM64 stripped | 72 KiB | ~3.3 KiB | Blood ~22× larger |
| Hello startup peak RSS | ~1.60 MB | ~1.58 MB | effectively tied |
| Benchmark process peak RSS | ~2.03 MB | ~1.71 MB | ~0.3 MB more |

The parser comparison is not perfectly like-for-like: Blood returns owned
`Vec<Component>` strings while the C benchmark mirrors ztoscoru's fixed-buffer
stack parsing. It also runs once at service start, so absolute time is
irrelevant. The state-machine loop is the fair codegen comparison.

Benchmark sources are in `perf/` (`bench.blood`, `bench.c`, `parse_bench.c`).

## Pros and cons from the experiment

### Pros

- **Raw speed is close to C.** LLVM native codegen put the pure state machine
  within ~25% of C in a tight loop, with no GC and no pause behavior.
- **Runtime cost is small.** Startup RSS was essentially the same as a minimal
  C program; a stripped binary is 72–101 KiB, which is negligible for a phone
  service even though it is 20–30× bigger than a minimal C hello.
- **Verification is the standout feature.** `verify` exhaustively explored 11
  states / 38 edges, proved the safety invariants, generated witnesses for
  three planted regressions, and `verify.property` handled random walks with
  shrinking. This fits ztoscoru's boot-crash guard and other small service
  state machines very well.
- **Effects fit service testing.** `needs`/`provide` maps naturally onto
  mockable service boundaries such as `ztos-ial`, files, clocks, and systemd
  operations; tests run in milliseconds and the incremental workflow is quick.
- **Parser/string code is workable.** The component-list parser port was small
  and matched ztoscoru's defaults and edge cases.
- **Output targets look sufficient for userspace.** `linux-arm64` executable
  and `@export` staticlib builds worked, and a Blood staticlib linked and ran
  with a small C harness on x86-64.
- **Dependencies are pinnable.** The workspace pins the compiler version and
  `package.lock` pins `verify` to a commit and hash.

### Cons

- **Pre-alpha, not production.** No backward compatibility before 1.0, known
  ownership-checker gaps, and unaudited crypto/TLS. This is disqualifying for
  the passcode vault, PAM module, keyring, updater, or any trust-boundary
  daemon today.
- **No driver story.** Blood has no bare-metal/freestanding target or kernel
  module support; this experiment remains userspace-only.
- **Linux service plumbing is DIY.** There are no first-party systemd, D-Bus,
  PAM, polkit, or PipeWire bindings in the listed packages; all of that needs
  hand-written FFI. Signal/exit semantics (`on_term`, `_exit`) and `poll`/
  daemon lifecycle behavior would need careful porting and testing.
- **Slightly slower on tight compute.** ~20–30% behind C on the state-step
  microbenchmark; not a blocker for control/policy logic, but not a speed win
  over C either.
- **Toolchain friction.** Blood needs Clang 16+; this host had none, so the
  experiment used Zig's bundled Clang via a wrapper translating target/march/
  linker flags, plus `BLOOD_CPU=generic` for arm64. Packaging the self-hosted
  compiler and `std-store` for Arch Linux ARM is not solved.
- **No aarch64 runtime validation yet.** arm64 artifacts compiled but were not
  run under QEMU or on the phone.
- **Only pure logic was exercised.** The experiment did not build a real
  daemon or test long-running service behavior, signals, or FFI-heavy
  integration.

## Running

Prerequisites: Blood 0.0.25 and Clang 16+. Get Blood from
<https://github.com/anomalyco/blood/releases> (or its installer) and keep its
`std-store` beside the `blood` binary.

```sh
cd experiments/blood
blood pkg lock
blood test
blood check
blood lint
```

If you only have Zig instead of a system Clang (as on the experiment host),
point Blood at the checked-in `zig cc` wrapper:

```sh
export BLOOD_CC="$PWD/toolchain/clang"
export BLOOD_STD_STORE=/path/to/blood/std-store   # when using a manual archive
export BLOOD_TOOLCHAIN=local
blood test
```

`zig cc` needs the flag translations in `toolchain/clang` (target triples,
`-march=x86-64-v3`, and linker flags Zig rejects). For `--target linux-arm64`,
also set `BLOOD_CPU=generic` with this wrapper to avoid a `-march=armv8.2`
spelling Zig does not parse. This wrapper is only a local workaround, not a
recommended bigOS build dependency.

Benchmarks:

```sh
cd experiments/blood/perf
blood build coru.perf.main -o bench-blood
zig cc -O3 -s bench.c -o bench-c
zig cc -O3 -s parse_bench.c -o parse-c
./bench-c && ./bench-blood && ./parse-c
rm bench-blood bench-c parse-c
```

## Conclusion

Performance is not the blocker: Blood is close enough to C for service-layer
logic and tiny in memory and disk terms. Use it first for **verification and
prototypes** (model-checking ztoscoru-style state machines, parser tests, or a
non-security leaf daemon behind an experimental flag). Do not migrate drivers
or security-critical daemons yet. Before a real service trial, the next
concrete steps would be a small daemon with systemd/D-Bus FFI, signal/exit
parity, and an aarch64 QEMU run.

# Code Signing Policy

**Current status: official Windows builds of webai2api are unsigned.**
SmartScreen may warn. Verify the official download source and file checksum,
then follow system and organizational security policies. If policy blocks
execution, contact your administrator; do not bypass it or disable protection.
A checksum checks file integrity, not publisher identity or software safety.

## 1. Scope

This policy covers Windows executables and their release archives, including
the desktop ZIPs. It describes the current release boundary and an optional
future signing process; it is not evidence that an artifact is signed.

## 2. Release authority

Only the project maintainer (GitHub account
[`duruoxian`](https://github.com/duruoxian)) may approve publication. Record the
source commit, version/tag and final artifact hashes. Desktop and plugin
releases are separate tracks.

## 3. CI is for validation and review artifacts only

GitHub Actions (`.github/workflows/build-release.yml`) runs release gates and
prepares artifacts for review with `contents: read`. It does **not** create or
overwrite GitHub Releases. An Actions artifact is neither a published release
nor proof of signing. Publication requires separate maintainer review and
approval of the final verified bytes.

## 4. Signing is an optional future maintenance step

[SignPath](https://signpath.org) is a possible future signing service, not a
claim of active signing or certificate sponsorship. If enabled, use a clean
checkout of the recorded source commit and submit the exact reviewed artifact.
Every signing request must require **manual approval by the maintainer**
(SignPath "Approver" role) in the SignPath console.

## 5. Checklist if signing is enabled later

1. Build from the recorded source, verify the complete package and retain its
   hashes as review evidence. CI may upload a review artifact, not a Release.
2. Submit the reviewed artifact to SignPath and obtain the maintainer's manual
   approval for that signing request.
3. Download the signed result; verify the Authenticode signer and timestamp
   (for example, with `Get-AuthenticodeSignature`). Revalidate package manifests
   and regenerate release checksums from the final bytes.
4. Review the final package before separately approved publication. Signing
   approval must not automatically create or overwrite a GitHub Release.

## 6. Third-party components disclosure

The release archive bundles third-party components:

- **`sha3_wasm_v1.wasm`** — a proof-of-work (PoW) solver WebAssembly module
  obtained from DeepSeek's public web client. It is redistributed inside the
  archive through the third-party PyPI package `deepseek-pow` (MIT-licensed
  community package, declared as a dependency in `pyproject.toml`; the module
  itself is DeepSeek-origin code).
- All other bundled binaries and libraries are open-source components under
  OSI-approved licenses (`wasmtime`, `curl_cffi`, `pywebview`, `fastapi`,
  `uvicorn`, etc.), as declared in `pyproject.toml`.

The project itself is MIT-licensed; review bundled components' licenses
separately. The service runs locally, stores account credentials and contacts
selected upstream providers. A signature would not guarantee the safety or
licensing of every dependency.

## 7. Contact

Maintainer: DuRuoxian — GitHub: [duruoxian](https://github.com/duruoxian)

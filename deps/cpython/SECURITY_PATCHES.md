# Embedded CPython maintenance

Embedded CPython uses the 3.13.18 maintenance release with the following
unmodified patches merged into upstream's 3.13 branch. Keep the upstream tests
and documentation in each patch. Remove a patch when updating to a maintenance
release that includes it.

| Patch | Upstream 3.13 commit | Change |
| --- | --- | --- |
| `0003` | [950b3787b3a6](https://github.com/python/cpython/commit/950b3787b3a63e9d1175c456c22a63f0b0e5df0d) | Validate HTTP response framing, preserving optional header whitespace |
| `0004` | [0f15713e237d](https://github.com/python/cpython/commit/0f15713e237d478862c0e948882fba8defd9ca4b) | Reject Windows drive-relative archive paths |
| `0005` | [56d893d8d44b](https://github.com/python/cpython/commit/56d893d8d44b75f2bd70d41d4a943346247d4603) | Apply cookie policy before expiring cookies |
| `0006` | [cf8df7df7f0f](https://github.com/python/cpython/commit/cf8df7df7f0fe282d98828878547034230dd0c81) | Remove the startup import path in archive CLIs |
| `0007` | [ffe572873595](https://github.com/python/cpython/commit/ffe572873595c6d12c9d96a6a0b0363f497432c4) | Discard cached IMAP responses on STARTTLS |
| `0008` | [b502bf03a8ad](https://github.com/python/cpython/commit/b502bf03a8ad97dd4a146c77b475073f6678b5ba) | Reject cookie attribute separators |
| `0009` | [ce7576dd2e92](https://github.com/python/cpython/commit/ce7576dd2e92016a16a4b3dd7be06b6131a67524) | Reject embedded null bytes in socket addresses |

Keep `scripts/test_embedded_python_security.py`: package CI runs it with the
installed interpreter on native AMD64 and ARM64. Run as a non-root user so
all maintained runtime checks execute.

The runtime keeps its 3.13 ABI. These patches affect the standard library and
interpreter; changing the container base alone cannot update this embedded copy.
The upstream IMAP patch accounts for 3.13's buffered file implementation rather
than copying the newer branch's read-ahead buffer logic.

Omnibus must invoke Bazel even at the same Python version so restored caches
cannot bypass changed source or patch inputs.

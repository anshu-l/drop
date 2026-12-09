# Vendored libraries

| File | Library | Version | License | Source | SHA-256 of file |
|---|---|---|---|---|---|
| `hash-wasm-sha256.umd.min.js` | [hash-wasm](https://github.com/Daninet/hash-wasm) (SHA-256 build only) | 4.13.0 | MIT (`hash-wasm.LICENSE`) | `npm pack hash-wasm@4.13.0` → `dist/sha256.umd.min.js` | `0ab0ba5a8242ca02d4403e08a60b9308cb7322a175c3a5c3071c595fad1e65de` |

The file is unmodified. It sets `globalThis.hashwasm` when loaded (as a classic script or a side-effect
ES module import). To update: `npm pack hash-wasm@<version>` in a scratch folder, copy
`package/dist/sha256.umd.min.js` and `package/LICENSE` here, update this table and run `scripts/test`.

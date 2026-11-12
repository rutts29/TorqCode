# Console fonts

The console embeds these files in the `fleet` binary and serves them itself (`/fonts/...`); the page loads nothing from the network. Each is the latin subset of an openly licensed family from Fontsource. Each file starts with the woff2 magic bytes `wOF2` (checked by `TestFontsServed`).

| File | Family, weight | Licence | Source |
|---|---|---|---|
| `syne-700.woff2` | Syne 700 (headings, tile values) | SIL Open Font License 1.1 | `@fontsource/syne` 5.3.0, `https://cdn.jsdelivr.net/fontsource/fonts/syne@latest/latin-700-normal.woff2`, downloaded 2026-11-12 |
| `inter-400.woff2` | Inter 400 (text) | SIL Open Font License 1.1 | `@fontsource/inter` 5.3.0, `https://cdn.jsdelivr.net/fontsource/fonts/inter@latest/latin-400-normal.woff2`, downloaded 2026-11-12 |
| `inter-600.woff2` | Inter 600 (labels, emphasis) | SIL Open Font License 1.1 | `@fontsource/inter` 5.3.0, `https://cdn.jsdelivr.net/fontsource/fonts/inter@latest/latin-600-normal.woff2`, downloaded 2026-11-12 |
| `jetbrains-mono-400.woff2` | JetBrains Mono 400 (paths, ids, hashes) | SIL Open Font License 1.1 | `@fontsource/jetbrains-mono` 5.3.0, `https://cdn.jsdelivr.net/fontsource/fonts/jetbrains-mono@latest/latin-400-normal.woff2`, downloaded 2026-11-12 |
| `jetbrains-mono-500.woff2` | JetBrains Mono 500 (agent names, job ids) | SIL Open Font License 1.1 | copied from `site/fonts/jetbrains-mono-500-normal.woff2` (`@fontsource/jetbrains-mono` 5.3.0; see `site/fonts/LICENSES.md`) |

`@latest` resolved to 5.3.0 of each package on 2026-11-12; the licence is the `license` field of that package's `package.json`. The OFL allows embedding these fonts in software and serving them with a page; it does not allow selling the font files on their own, and a modified font may not keep the family's reserved name. Full text: https://openfontlicense.org.

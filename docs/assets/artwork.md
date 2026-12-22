# BuildWhy artwork

The symbol is a stack of two open folds supporting a cut sheet. The detached
amber corner is the one changed input. Color reinforces the physical gap; it
is not the only signal. Both the mark and all eight letterforms in the wordmark
are original vector paths, not glyphs from a font. The artwork is covered by
the [repository MIT license](../../LICENSE).

| Asset | Canvas | Use |
| --- | --- | --- |
| [mark.svg](mark.svg) | 192 × 192 | Square project icon; keep at least 24 px wide. |
| [hero.svg](hero.svg) | 1200 × 374 | README banner; scale proportionally. |
| [social-preview.png](social-preview.png) | 1280 × 640 | Opaque image for the repository social preview. |
| [social-preview.svg](social-preview.svg) | 1280 × 640 | Editable source of the social preview. |

**Palette:** ink `#102B27`, mint `#D7F0DF`, ivory `#F5F4E8`, changed amber
`#FFBC63`. Supporting captions use system sans and monospace fallbacks.
No fonts, images, scripts, or remote assets are embedded or fetched.

**Example data:** the file is `web/index.html` from the included demo. For the
two revisions, POSIX mode 0644, and the default fingerprint domain, the local
file fingerprints begin with `ccb2f41d` and `813a76db`. Each strip plots the
first 28 hex digits as vertical strokes. This illustrates changed file inputs,
not Docker cache keys, layer digests, or cache-hit rates.

**Alt text for the hero:** BuildWhy: Find the first changed build input. A
highlighted corner in a stack points to web/index.html.

To regenerate the social PNG from this folder with Inkscape:

```sh
inkscape social-preview.svg --export-type=png --export-filename=social-preview.png
```

Keep the PNG as the social-preview upload. An external application rendering
the SVG may pick a different local font for the supporting text; the actual
wordmark and the geometry do not depend on fonts.

# Third-party files in this kit

Each licence file sits next to the file it covers. All were taken unchanged from the npm registry.

| File | Project and version | Licence | Licence file | Source |
|---|---|---|---|---|
| `vendor/rough.js` | Rough.js 4.6.6 (`bundled/rough.js`) | MIT | `vendor/rough.LICENSE` | https://github.com/pshihn/rough (npm `roughjs`) |
| `vendor/d3-force.min.js` | d3-force 3.0.1 | ISC | `vendor/d3-force.LICENSE` | https://github.com/d3/d3-force |
| `vendor/d3-quadtree.min.js` | d3-quadtree 3.0.2 | ISC | `vendor/d3-quadtree.LICENSE` | https://github.com/d3/d3-quadtree |
| `vendor/d3-dispatch.min.js` | d3-dispatch 3.0.2 | ISC | `vendor/d3-dispatch.LICENSE` | https://github.com/d3/d3-dispatch |
| `vendor/d3-timer.min.js` | d3-timer 3.0.2 | ISC | `vendor/d3-timer.LICENSE` | https://github.com/d3/d3-timer |
| `fonts/shantell-sans-latin-{400,700}-normal.woff2` | Shantell Sans (Arrow Type), via @fontsource/shantell-sans 5.3.0 | SIL OFL 1.1 | `fonts/shantell-sans.OFL.txt` | https://github.com/arrowtype/shantell-sans ; files from https://github.com/fontsource/font-files (fonts/google/shantell-sans) |
| `fonts/atkinson-hyperlegible-latin-{400,700}-normal.woff2` | Atkinson Hyperlegible (Braille Institute), via @fontsource/atkinson-hyperlegible 5.3.0 | SIL OFL 1.1 | `fonts/atkinson-hyperlegible.OFL.txt` | https://fontsource.org/fonts/atkinson-hyperlegible ; files from https://github.com/fontsource/font-files (fonts/google/atkinson-hyperlegible) |

Everything else (the CSS, the scripts, `art/*.svg`, the sample JSON) is original work for this kit.
The art is drawn with Rough.js from seeded shapes plus hand-written paths; no artwork was copied.
The fonts are bundled, so no font CDN is called at run time. In CSS the families are renamed
"PA Hand" and "PA Body"; the font files themselves are unmodified.

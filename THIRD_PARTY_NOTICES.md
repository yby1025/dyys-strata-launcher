# Third-party notices

## Strata engine host (engine_host/)

`engine_host/` is a verbatim, unmodified copy of the Python control/CLI/serve
layer of the upstream Strata project:

- Upstream: https://github.com/Niko1221/Strata
- License: MIT License
- Copyright (c) 2026 Niko1221 and the Strata contributors

The full MIT text is reproduced in `web/index.html` (about page) and below.
Per-component license files shipped inside `engine_host/` (e.g.
`data/dflash2-tuned/LICENSE`, `serve/web/vendor/katex/LICENSE`) are kept in
place and apply to their respective subtrees.

```
MIT License

Copyright (c) 2026 Niko1221 and the Strata contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Not included in this repository

- `engine/` — compiled Strata engine binaries (strata.exe, CUDA runtime DLLs).
  Obtain them from the official Strata distribution / portable package, or let
  the launcher's built-in updater fetch them. Their license terms come from
  the upstream distribution.
- `python/` — an embedded CPython runtime. Use your own Python 3.12+ instead,
  or copy the embedded runtime from the official portable package.
- Model weights, user profiles, presets, logs and caches — never part of this
  repository.
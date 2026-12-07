# r5r Java core

`r5r.jar` is the Java part of the [r5r](https://github.com/ipea/r5r) R package, release v2.5.0
(file `r-package/inst/jar/r5r.jar` at tag `v2.5.0`, sha256 `e684b9ad12ee4292bab84df36de5e5129cf77a7f4fc2eec1a6b652c53efa48e1`).
The app drives it from Python with JPype (`app/engine_r5r.py`), so R itself is not needed.

It runs on the R5 v7.6 engine jar, which `engine_r5r.py` downloads once from
https://github.com/conveyal/r5/releases/tag/v7.6 into `data/r5r/` and checks by sha256.

r5r is dual-licensed GPL-3.0-or-later or MIT; it is used here under the MIT license (`LICENSE-MIT.md`).
Authors: Marcus Saraiva, Rafael H. M. Pereira, Daniel Herszenhut, Alex Magnus, Matthew Wigginton Bhagat-Conway and contributors (Ipea).

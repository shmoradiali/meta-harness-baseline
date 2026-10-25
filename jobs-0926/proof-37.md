Try to prove the following statement. 
You are to really attempt to solve it, regardless of the fact it is open.

## Execution environment
You have shell commands, Python 3 (`python` and `python3`), Node.js (`node`), and
SageMath 9.5 (`sage`). Python includes NumPy, SciPy, SymPy, NetworkX, pandas,
scikit-learn, gmpy2, and Z3. Use `sage -c '...'` for Sage expressions, or
`sage -python script.py` with `from sage.all import *` for Sage-enabled Python.
Sage uses its own Python interpreter; it is not imported from the regular Python venv.

There is no public internet access or web search. Do not try to access websites,
remote APIs, or install packages. `/work` is your writable working directory and starts empty. Installed libraries can be read elsewhere.
The main challenge is mathematical reasoning. Therefore, the tools might not even be necessary.
Use them only if you think they will help you solve the problem.


For every positive integer \(d\), every nonempty finite set \(P\subset\mathbb R^d\) lying on a sphere, and every positive integer \(k\), there exists a positive integer \(n\) such that every colouring \(\chi:\mathbb R^n\to\{1,\ldots,k\}\) contains a monochromatic congruent copy of \(P\). Lying on a sphere means that there exist \(c\in\mathbb R^d\) and \(\rho>0\) with \(\|p-c\|=\rho\) for every \(p\in P\). Here \(\|\cdot\|\) denotes the Euclidean norm, a congruent copy is the image of an injective map \(f:P\to\mathbb R^n\) satisfying \(\|f(p)-f(q)\|=\|p-q\|\) for all \(p,q\in P\), and monochromatic means that \(\chi(f(p))\) is independent of \(p\in P\). No regularity assumptions are imposed on the colourings.

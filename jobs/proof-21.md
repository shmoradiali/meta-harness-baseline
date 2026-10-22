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


A lattice polytope in \(\mathbb{R}^n\) is the convex hull of a finite nonempty subset of \(\mathbb{Z}^n\). For an integer \(k\geq 0\), write \(kP=\{kx:x\in P\}\). Such a polytope has the integer decomposition property if, for every integer \(k\geq 1\), every \(p\in kP\cap\mathbb{Z}^n\) can be written as \(p=p_1+\cdots+p_k\) with \(p_i\in P\cap\mathbb{Z}^n\). If \(d\) is the dimension of the affine hull of \(P\), define the coefficients \(h_0^*,\ldots,h_d^*\) by the formal power series identity
\[
\sum_{m=0}^{\infty}|mP\cap\mathbb{Z}^n|z^m=\frac{\sum_{i=0}^d h_i^*z^i}{(1-z)^{d+1}}.
\]
For every positive integer \(n\) and every lattice polytope \(P\subseteq\mathbb{R}^n\) with the integer decomposition property, there exists an index \(j\in\{0,\ldots,d\}\) satisfying
\[
h_0^*\leq\cdots\leq h_j^*\geq h_{j+1}^*\geq\cdots\geq h_d^*.
\]

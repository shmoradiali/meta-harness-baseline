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


For every finite-dimensional unital associative algebra \(A\) over \(\mathbb C\), if there exists an integer \(N\geq 1\) such that \(\mathrm{HH}_n(A)=0\) for every integer \(n\geq N\), then \(\operatorname{gldim}A<\infty\). Here \(\operatorname{gldim}A\) is the supremum of the projective dimensions of all right \(A\)-modules, with projective dimension defined to be infinite when no finite projective resolution exists. The Hochschild homology \(\mathrm{HH}_n(A)\) is the degree-\(n\) homology of the chain complex \(C_n(A)=A^{\otimes_{\mathbb C}(n+1)}\) for \(n\geq 0\), with \(b_0=0\) and differential, for \(n\geq 1\),
\[
b_n(a_0\otimes\cdots\otimes a_n)=\sum_{i=0}^{n-1}(-1)^i a_0\otimes\cdots\otimes(a_i a_{i+1})\otimes\cdots\otimes a_n+(-1)^n(a_n a_0)\otimes a_1\otimes\cdots\otimes a_{n-1}.
\]

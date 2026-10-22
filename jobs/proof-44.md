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


A Kahler metric on a complex manifold with complex structure \(J\) means a Riemannian metric \(g\) such that \(g(Ju,Jv)=g(u,v)\) and the associated form \(\omega_g(u,v)=g(Ju,v)\) is closed. Write \(T(g)=\int_X S_g\,dV_g\), where \(S_g\) is the Riemannian scalar curvature and \(dV_g\) is the Riemannian volume form. A connected compact complex manifold \(X\) of complex dimension \(n\geq 1\) is called uniruled if there exist a connected compact complex manifold \(Y\) of dimension \(n-1\) and a dominant meromorphic map \(\mathbb{P}^1(\mathbb{C})\times Y\dashrightarrow X\), where dominant means that the image is dense in \(X\). For every integer \(n\geq 1\), every connected compact complex manifold \(X\) of complex dimension \(n\) which admits a Kahler metric and is uniruled admits a Kahler metric \(g\) with \(T(g)>0\).

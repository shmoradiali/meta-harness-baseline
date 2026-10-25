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


A polygonal disk is a bounded closed region \(\Omega\subset\mathbb R^2\) whose boundary is a simple closed polygonal curve. A finite conforming nondegenerate straight-line triangulation \(\Delta\) of \(\Omega\) is a finite collection of closed triangles of positive area whose union is \(\Omega\), such that two distinct triangles intersect in a common full edge, a common vertex, or the empty set. Let \(V(\Delta)\) be the set of all vertices, including boundary vertices. Define \(S^1_3(\Delta)\) to be the vector space of functions \(s:\Omega\to\mathbb R\) such that each restriction \(s|_T\) is a polynomial in two variables of total degree at most three, and the polynomial pieces and their Cartesian first derivatives agree at every point of every intersection of triangles. No boundary values or derivatives are prescribed. For every polygonal disk \(\Omega\), every finite conforming nondegenerate straight-line triangulation \(\Delta\) of \(\Omega\), and every function \(f:V(\Delta)\to\mathbb R\), there exists \(s\in S^1_3(\Delta)\) satisfying \(s(v)=f(v)\) for every \(v\in V(\Delta)\).

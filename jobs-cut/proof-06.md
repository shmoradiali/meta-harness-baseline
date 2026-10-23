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


For every bounded closed polygonal region \(\Omega\subset\mathbb R^2\) homeomorphic to the closed unit disk, and every finite conforming triangulation \(\mathcal T\) of \(\Omega\), the following dimension formula holds. Here a conforming triangulation consists of closed straight-sided triangles of positive area whose union is \(\Omega\), with the intersection of any two distinct triangles either empty, a common vertex, or a common full edge. Let \(E_0\) be the number of edges whose relative interiors lie in the interior of \(\Omega\), and let \(V_0\) be the number of vertices in the interior of \(\Omega\). An interior vertex is called singular if exactly four edges are incident to it and the supporting lines of those edges form a set of exactly two distinct lines; let \(\sigma\) be the number of singular interior vertices. Let \(S_3^1(\mathcal T)\) be the real vector space of continuous functions \(s:\Omega\to\mathbb R\) that are continuously differentiable on the interior of \(\Omega\), whose first partial derivatives extend continuously to \(\Omega\), and whose restriction to every triangle of \(\mathcal T\) is a polynomial in two variables of total degree at most three. Then
\[
\dim_{\mathbb R} S_3^1(\mathcal T)=10+3E_0-7V_0+\sigma.
\]

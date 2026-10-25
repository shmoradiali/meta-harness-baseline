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


For every smooth, connected, complete, noncompact Riemannian three-manifold \((M,g)\) without boundary such that \(\operatorname{Ric}_g(v,v)\geq 0\) for every tangent vector \(v\) and \(M\) has exactly one end, and for every point \(p\in M\),
\[
\limsup_{R\to\infty}\frac{1}{R}\int_{B_g(p,R)}\operatorname{Scal}_g\,dV_g\leq 8\pi.
\]
Here \(d_g\) is the Riemannian distance, completeness means completeness for \(d_g\), \(B_g(p,R)=\{x\in M:d_g(p,x)<R\}\), \(dV_g\) is the Riemannian volume measure, and \(\operatorname{Scal}_g=\operatorname{tr}_g\operatorname{Ric}_g\). Having exactly one end means that there is an exhaustion by compact sets \(K_j\), with \(K_j\subset\operatorname{int}K_{j+1}\), \(\bigcup_{j=1}^{\infty}K_j=M\), and \(M\setminus K_j\) connected for every \(j\). The limsup is interpreted in the extended nonnegative real numbers.

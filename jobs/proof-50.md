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


Let \((X,d)\) be any nonempty compact metric space and let \(T:X\to X\) be a homeomorphism. Suppose that the system is topologically transitive: for every two nonempty open sets \(U,V\subset X\), there is an integer \(n\geq 0\) such that \(U\cap T^{-n}V\neq\varnothing\). Suppose also that the system is null in the following sense. For a finite open cover \(\mathcal U\) of \(X\), let \(N(\mathcal U)\) be the least cardinality of a subcover, and, for integers \(0\leq t_1<\cdots<t_m\), define
\[
\bigvee_{j=1}^{m}T^{-t_j}\mathcal U
=\left\{\bigcap_{j=1}^{m}T^{-t_j}U_j:U_1,\ldots,U_m\in\mathcal U\right\}.
\]
Assume that for every finite open cover \(\mathcal U\) and every strictly increasing sequence \((t_j)_{j\geq 1}\) of nonnegative integers,
\[
\limsup_{m\to\infty}\frac{1}{m}\log N\left(\bigvee_{j=1}^{m}T^{-t_j}\mathcal U\right)=0.
\]
Then \((X,T)\) is mean equicontinuous: for every \(\varepsilon>0\), there is \(\delta>0\) such that all \(x,y\in X\) with \(d(x,y)<\delta\) satisfy
\[
\limsup_{M\to\infty}\frac{1}{M}\sum_{j=0}^{M-1}d(T^jx,T^jy)<\varepsilon.
\]

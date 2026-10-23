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


Let \(p\) be an arbitrary real number with \(1<p<\infty\). All integrals below are with respect to Lebesgue measure. Let \(L^p(\mathbb R)\) denote the space of measurable complex-valued functions, modulo equality almost everywhere, with norm \(\|f\|_p=(\int_{\mathbb R}|f(x)|^p\,dx)^{1/p}<\infty\). For \(f\in L^p(\mathbb R)\), define its centered maximal function by
\[
M_{\mathrm c}f(x)=\sup_{r>0}\frac{1}{2r}\int_{x-r}^{x+r}|f(y)|\,dy.
\]
Define
\[
c_p=\frac{p}{p-1}\sup_{t>1}\frac{(t+1)^{1-1/p}+(t-1)^{1-1/p}}{2t}.
\]
For every \(f\in L^p(\mathbb R)\),
\[
\|M_{\mathrm c}f\|_p\le c_p\|f\|_p.
\]

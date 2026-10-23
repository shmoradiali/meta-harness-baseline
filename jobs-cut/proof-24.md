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


For every measurable probability density \(f:\mathbb R\to[0,\infty)\) that is log-concave, meaning that
\[
f((1-\theta)x+\theta y)\ge f(x)^{1-\theta}f(y)^\theta
\quad\text{for all }x,y\in\mathbb R,\quad 0<\theta<1,
\]
the following assertion holds. Let \(X,Y\) be independent real random variables with common density \(f\), and let \(p_t\) denote the density of \(\sqrt tX+\sqrt{1-t}Y\), for \(t\in[0,1]\). Assume that, for every \(t\in[0,1]\),
\[
\int_{\mathbb R}|p_t(x)\log p_t(x)|\,dx<\infty,
\]
where logarithms are natural and \(0\log0=0\). Defining
\[
F_f(t)=-\int_{\mathbb R}p_t(x)\log p_t(x)\,dx,
\]
one has
\[
F_f((1-\lambda)a+\lambda b)\ge(1-\lambda)F_f(a)+\lambda F_f(b)
\quad\text{for all }a,b\in[0,1],\quad\lambda\in[0,1].
\]

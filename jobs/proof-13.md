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


For every function \(f\in C^\infty([0,\infty)\times\mathbb R;(0,\infty))\) satisfying the following conditions, its entropy production is nonincreasing in time. For every \(t\geq 0\), assume
\[
\int_{\mathbb R}f(t,v)\,\mathrm dv=1,
\qquad
\int_{\mathbb R}f(t,v)\bigl(v^2+|\log f(t,v)|\bigr)\,\mathrm dv<\infty,
\]
and assume that \(f\) solves
\[
\partial_t f(t,v)=Q(f(t),f(t))(v),
\]
where, for functions \(g,h\) on \(\mathbb R\),
\[
Q(g,h)(v)=\frac{1}{2\pi}\int_0^{2\pi}\int_{\mathbb R}\bigl(g(v')h(v_*')-g(v)h(v_*)\bigr)\,\mathrm dv_*\,\mathrm d\theta,
\quad
v'=v\cos\theta-v_*\sin\theta,
\quad
v_*'=v\sin\theta+v_*\cos\theta.
\]
Assume that the integrals defining \(Q(f(t),f(t))(v)\) are absolutely convergent and that the entropy production
\[
D(f(t))=-\int_{\mathbb R}Q(f(t),f(t))(v)\log f(t,v)\,\mathrm dv
\]
is absolutely convergent and continuously differentiable in \(t\). Then
\[
\frac{\mathrm d}{\mathrm dt}D(f(t))\leq 0\qquad\text{for every }t\geq 0.
\]
All time derivatives at \(t=0\) are understood as right derivatives.

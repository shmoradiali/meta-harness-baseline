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


Let \(\mathcal S(\mathbb R^3)\) be the space of smooth functions \(g\) such that \(\sup_{v\in\mathbb R^3}(1+|v|)^N|\partial_v^\alpha g(v)|<\infty\) for every nonnegative integer \(N\) and every multi-index \(\alpha\). For \(v,v_*\in\mathbb R^3\) and \(\sigma\in\mathbb S^2=\{x\in\mathbb R^3:|x|=1\}\), set
\[
v'=\frac{v+v_*}{2}+\frac{|v-v_*|}{2}\sigma,\qquad v_*'=\frac{v+v_*}{2}-\frac{|v-v_*|}{2}\sigma.
\]
Define the collision operator
\[
Q(g,g)(v)=\frac{1}{4\pi}\int_{\mathbb R^3}\int_{\mathbb S^2}\bigl(g(v')g(v_*')-g(v)g(v_*)\bigr)\,\mathrm d\sigma\,\mathrm dv_*,
\]
where \(\mathrm d\sigma\) is surface area measure and \(\mathrm dv_*\) is Lebesgue measure. For every \(T>0\) and every \(f\in C^2([0,T];\mathcal S(\mathbb R^3))\), with time derivatives continuous in the Schwartz topology, satisfying
\[
f(t,v)>0,\qquad \int_{\mathbb R^3}f(t,v)\,\mathrm dv=1,\qquad \partial_t f(t,v)=Q(f(t,\cdot),f(t,\cdot))(v)
\]
for all \(t\in[0,T]\) and \(v\in\mathbb R^3\), suppose that the entropy production
\[
D_f(t)=-\int_{\mathbb R^3}Q(f(t,\cdot),f(t,\cdot))(v)\log f(t,v)\,\mathrm dv
\]
is finite and continuously differentiable on \([0,T]\). Then \(D_f(t)\leq D_f(s)\) whenever \(0\leq s\leq t\leq T\). Here \(\log\) denotes the natural logarithm.

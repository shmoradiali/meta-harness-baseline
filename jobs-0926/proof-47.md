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


For an entire function \(F\), put \(M(r,F)=\max_{|z|=r}|F(z)|\) and define its order by \(\rho(F)=\limsup_{r\to\infty}\log\log M(r,F)/\log r\). An entire function is called transcendental if it is not a polynomial. For a nonconstant meromorphic function \(g\) on \(\mathbb C\) and \(a\in\{0,\infty\}\), let \(n(t,a,g)\) count, with multiplicity, the zeros of \(g\) in \(|z|\leq t\) when \(a=0\), and its poles there when \(a=\infty\); \(n(0,a,g)\) denotes the corresponding multiplicity at the origin. For \(r\geq1\), define
\[
N(r,a,g)=n(0,a,g)\log r+\int_0^r\frac{n(t,a,g)-n(0,a,g)}{t}\,dt,
\]
\[
m(r,g)=\frac{1}{2\pi}\int_0^{2\pi}\log^+|g(re^{i\theta})|\,d\theta,
\qquad T(r,g)=m(r,g)+N(r,\infty,g),
\]
where \(\log^+x=\max\{0,\log x\}\) for \(x>0\), with \(\log^+0=0\). Define the deficiency at zero by
\[
\delta(0,g)=1-\limsup_{r\to\infty}\frac{N(r,0,g)}{T(r,g)}.
\]
For every transcendental entire function \(F\) on \(\mathbb C\) with \(\rho(F)<1/2\), one has
\[
\delta\!\left(0,\frac{F'}{F}\right)=0,
\]
where \(F'\) is the complex derivative and \(F'/F\) is regarded as a meromorphic function.

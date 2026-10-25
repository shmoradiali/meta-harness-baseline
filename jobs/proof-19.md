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


Let \(n\geq 1\) be an integer, let \(U\subseteq\mathbb{R}^n\) be an open set containing \(\mathbb{R}_+^n:=\{x\in\mathbb{R}^n:x_i\geq 0\text{ for all }i\}\), and let \(f\in C^1(U)\). Write \(\mathbb{R}_{++}^n:=\{x\in\mathbb{R}^n:x_i>0\text{ for all }i\}\), and, for \(x,y\in\mathbb{R}_{++}^n\), define
\[
D(y,x):=\sum_{i=1}^n\left[y_i\log\left(\frac{y_i}{x_i}\right)-y_i+x_i\right].
\]
Suppose that there is a constant \(L>0\) such that
\[
f(y)\leq f(x)+\sum_{i=1}^n\partial_i f(x)(y_i-x_i)+L D(y,x)
\qquad(x,y\in\mathbb{R}_{++}^n).
\]
For any \(x_0\in\mathbb{R}_{++}^n\) and real stepsizes \((\alpha_k)_{k\geq 0}\) satisfying
\[
0<\alpha_k\leq L^{-1},\qquad
\sum_{k=0}^{\infty}\alpha_k=\infty,\qquad
\sum_{k=0}^{\infty}\alpha_k^2<\infty,
\]
define a sequence coordinatewise by
\[
x_{k+1,i}=x_{k,i}\exp\bigl(-\alpha_k\partial_i f(x_k)\bigr),
\qquad i=1,\ldots,n,\quad k\geq 0.
\]
If this sequence is bounded and satisfies \(f(x_{k+1})\leq f(x_k)\) for every \(k\), then every accumulation point \(\bar x\) is Karush--Kuhn--Tucker stationary for minimizing \(f\) over \(\mathbb{R}_+^n\); that is,
\[
\bar x_i\geq 0,\qquad \partial_i f(\bar x)\geq 0,\qquad
\bar x_i\partial_i f(\bar x)=0
\qquad(i=1,\ldots,n).
\]
Here an accumulation point means a limit \(x_{k_j}\to\bar x\) along a strictly increasing sequence of indices.

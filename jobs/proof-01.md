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


There exists a function \(f:\mathbb{R}\to\mathbb{R}\) satisfying
\[
f\left(\frac{x+2y}{3}\right)\leq\frac{f(x)+2f(y)}{3}\qquad\text{for all }x,y\in\mathbb{R}\text{ with }x\leq y,
\]
for which there exist \(u,v\in\mathbb{R}\) such that
\[
f\left(\frac{u+2v}{3}\right)>\frac{f(u)+2f(v)}{3}.
\]

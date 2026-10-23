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


For an integer \(n\geq 1\), a bounded connected Lipschitz domain \(\Omega\subset\mathbb{R}^n\), and a real parameter \(\alpha>0\), let \(\lambda_j(\Omega;\alpha)\) be the eigenvalues, listed in nondecreasing order and repeated according to multiplicity, of the self-adjoint operator in \(L^2(\Omega)\) associated with the quadratic form
\[
\mathfrak a_{\Omega,\alpha}[u]=\int_\Omega |\nabla u|^2\,dx+\alpha\int_{\partial\Omega}|\operatorname{Tr}u|^2\,dS,\qquad u\in H^1(\Omega).
\]
Here \(H^1(\Omega)\) is the Sobolev space of square-integrable functions with square-integrable weak first derivatives, \(\operatorname{Tr}u\) is the boundary trace, and \(dS\) is \((n-1)\)-dimensional surface measure. Thus the same Robin parameter is imposed on the entire boundary, and \(0<\lambda_1(\Omega;\alpha)<\lambda_2(\Omega;\alpha)\). For every integer \(n\geq 1\), every bounded connected Lipschitz domain \(\Omega\subset\mathbb{R}^n\), and every pair \(0<\alpha<\beta\), one has
\[
\frac{\lambda_2(\Omega;\alpha)}{\lambda_1(\Omega;\alpha)}\geq\frac{\lambda_2(\Omega;\beta)}{\lambda_1(\Omega;\beta)}.
\]

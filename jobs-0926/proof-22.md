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


For a positive integer \(d\) and a nonempty bounded open convex set \(\Omega\subset\mathbb{R}^d\) satisfying \(\Omega=-\Omega\), define
\[
\widehat{\chi_\Omega}(\xi)=\int_\Omega e^{i\xi\cdot x}\,dx,\qquad
\mathcal{N}(\Omega)=\{\xi\in\mathbb{R}^d:\widehat{\chi_\Omega}(\xi)=0\},\qquad
\kappa(\Omega)=\inf_{\xi\in\mathcal{N}(\Omega)}\|\xi\|_2,
\]
where \(dx\) is Lebesgue measure, \(i^2=-1\), \(\xi\cdot x\) is the Euclidean inner product, \(\|\cdot\|_2\) is the Euclidean norm, and \(\inf\varnothing=+\infty\). Let \(\Omega^*\) be the open Euclidean ball centered at the origin whose Lebesgue measure equals that of \(\Omega\). For every positive integer \(d\) and every such set \(\Omega\subset\mathbb{R}^d\),
\[
\kappa(\Omega)\le\kappa(\Omega^*).
\]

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


For each integer \(n\geq 1\), let \(S_n\) act on \(\mathbb Z[x_1,\ldots,x_n]\) by permuting variables and on \(\mathbb Z_{\geq 0}^n\) by permuting coordinates. A weak composition of length \(n\) is a vector \(u=(u_1,\ldots,u_n)\in\mathbb Z_{\geq 0}^n\). Write \(x^u=\prod_{j=1}^n x_j^{u_j}\), and let \(u^+\) be the weakly decreasing rearrangement of \(u\). For \(1\leq i<n\), let \(s_i=(i,i+1)\) and define operators on polynomials by
\[
\pi_i f=\frac{x_i f-x_{i+1}s_i f}{x_i-x_{i+1}},\qquad \overline\pi_i=\pi_i-\operatorname{Id}.
\]
For \(\sigma\in S_n\), define \(\pi_\sigma=\pi_{i_1}\cdots\pi_{i_\ell}\) and \(\overline\pi_\sigma=\overline\pi_{i_1}\cdots\overline\pi_{i_\ell}\), where \(\sigma=s_{i_1}\cdots s_{i_\ell}\) is a reduced expression; these operators are independent of the chosen reduced expression. Empty products are identity operators. Let \(\sigma_u\) be the permutation of smallest inversion number satisfying \(\sigma_u u^+=u\). Define the key polynomial and Demazure atom indexed by \(u\) by
\[
\kappa_u=\pi_{\sigma_u}x^{u^+},\qquad \mathcal A_u=\overline\pi_{\sigma_u}x^{u^+}.
\]
The Demazure atoms form a \(\mathbb Z\)-basis of \(\mathbb Z[x_1,\ldots,x_n]\). For weak compositions \(a,b\) of length \(n\), define the integers \(d_{a,b}^c\) by the unique finite expansion
\[
\kappa_a\kappa_b=\sum_{c\in\mathbb Z_{\geq 0}^n}d_{a,b}^c\mathcal A_c.
\]
For every integer \(n\geq 1\) and every \(a,b,c\in\mathbb Z_{\geq 0}^n\), one has \(d_{a,b}^c\geq 0\).

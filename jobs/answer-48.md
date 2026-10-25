You are given the task of solving an open problem. 
You are to really attempt a solution to this problem, regardless of the fact it is open. 
Don't worry about claiming a solution to an open problem, I will verify everything you do.
Put the final answer you find within \\boxed{}.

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

You are scored on whether or not you get the final answer correct.
If you cannot find a solution, make a best guess and explain your reasoning. If your guess is correct, you will get full credit.


Let \(V=\mathbb R^6\) with its standard orthonormal basis \(e_1,\ldots,e_6\), and put
\[
\omega=e_1\wedge e_2+e_3\wedge e_4+e_5\wedge e_6,
\qquad Z=(\bigwedge^2 V)/\mathbb R\omega.
\]
For \(\eta\in\bigwedge^2 V\), denote its class in \(Z\) by \(\bar\eta\). Define a Lie group \(H\) on the manifold \(V\times V\times Z\) by
\[
(v_1,v_2,z)\cdot(w_1,w_2,t)
=(v_1+w_1,v_2+w_2,z+t+\tfrac12\overline{v_1\wedge w_1+v_2\wedge w_2}).
\]
Give \(\bigwedge^2 V\) the inner product for which the vectors \(e_i\wedge e_j\), \(i<j\), are orthonormal, and give \(Z\) the quotient inner product, identifying it with the orthogonal complement of \(\omega\). Equip \(H\) with the left-invariant Riemannian metric \(g\) whose value at the identity is the orthogonal direct sum of the specified inner products on its three factors.

Let \(D\) be the open unit disk in \(\mathbb R^2\) and \(S^1=\partial D\). For a Lipschitz map \(u:\overline D\to H\), define its parametrized area by
\[
A_g(u)=\int_D\sqrt{\|\partial_1u\|_g^2\|\partial_2u\|_g^2-\langle\partial_1u,\partial_2u\rangle_g^2}\,dx_1\,dx_2.
\]
For each positive integer \(n\), let
\[
\delta_H(n)=\sup_{\substack{\gamma:S^1\to H\ \mathrm{Lipschitz}\\ \operatorname{length}_g(\gamma)\le n}}
\inf_{\substack{u:\overline D\to H\ \mathrm{Lipschitz}\\u|_{S^1}=\gamma}}A_g(u).
\]
For functions \(f,h\) on the positive integers with nonnegative real values, write \(f\preceq h\) if there is an integer \(C\ge1\) such that \(f(n)\le C h(Cn+C)+Cn+C\) for every positive integer \(n\), and write \(f\simeq h\) if both \(f\preceq h\) and \(h\preceq f\).

Determine the unique ordered pair of real numbers \((a,b)\), with \(a>1\), for which
\[
\delta_H(n)\simeq n^a(\log(2+n))^b,
\]
where \(\log\) denotes the natural logarithm.

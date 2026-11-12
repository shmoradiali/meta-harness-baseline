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


Fix two distinct primes \(p\) and \(q\), and work over \(\mathbb C\). All morphisms and group actions below are over \(\mathbb C\), and actions are not required to be faithful.

If a finite abelian group \(G\) acts on a scheme \(X\) and \(z\in X\) is any point, let \(Gz\) denote its orbit and let \(\kappa(x)\) denote the residue field at a point \(x\). Define
\[
O_z=\coprod_{x\in Gz}\operatorname{Spec}\kappa(x),
\]
with the action induced by \(G\) on the points and their residue fields, and write \(i_z:O_z\to X\) for the natural equivariant morphism.

Say that \(G\) has property \(\mathcal P\) if the following holds. For every positive-dimensional smooth separated scheme \(X\) of finite type over \(\mathbb C\) with a \(G\)-action, every invariant closed subscheme \(Z\subset X\) whose underlying space contains no irreducible component of \(X\), and every point \(z\in Z\), there exist:

* a separated finite-type scheme \(X'\) with a \(G\)-action, an equivariant étale morphism \(f:X'\to X\), and an equivariant morphism \(s:O_z\to X'\) satisfying \(f\circ s=i_z\);
* a smooth separated finite-type scheme \(W\) with a \(G\)-action and a group homomorphism \(\chi:G\to\mathbb C^{\times}\);
* an equivariant morphism
\[
\varphi=(\psi,\nu):X'\longrightarrow W\times_{\mathbb C}\mathbb A^1_{\chi},
\]
where \(\mathbb A^1_{\chi}\) is the affine line with the linear action \(g\cdot a=\chi(g)a\), and the product has the diagonal action.

Writing \(Z'=X'\times_X Z\), these data must satisfy all four conditions:
1. \(\varphi\) is étale;
2. \(\varphi|_{Z'}\) is a closed immersion;
3. \(\psi|_{Z'}:Z'\to W\) is finite;
4. if \(D=\varphi(Z')\) is given the closed subscheme structure supplied by condition 2, then the induced morphism \(\varphi^{-1}(D)\to D\) is an isomorphism, where the inverse image is scheme-theoretic.

For integers \(a,b\geq0\), let \(c_{a,b}\) be the number of isomorphism classes of nontrivial finite abelian groups of order \(p^a q^b\) having property \(\mathcal P\); thus the group of order one is not counted. For independent formal variables \(u,v\), determine the generating series
\[
F(u,v)=\sum_{a=0}^{\infty}\sum_{b=0}^{\infty}c_{a,b}u^a v^b
\]
as a rational function of \(u\) and \(v\).
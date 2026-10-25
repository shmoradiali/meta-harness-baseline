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


For each integer \(n\ge2\), define \(q_n(x)=x_1^2+\cdots+x_n^2-x_{n+1}^2-x_{n+2}^2\) on \(\mathbb R^{n+2}\). Let \(\operatorname{SO}(q_n)\) be the group of determinant-one real matrices preserving \(q_n\), and let \(G_n\) be its identity component. Writing \(e_i\) for the standard basis vectors, let \(H_n\) be the identity component of the subgroup of \(G_n\) fixing \(e_{n+2}\).

Set \(\ell_0=\operatorname{span}(e_1+e_{n+1})\) and \(E_0=\operatorname{span}(e_1+e_{n+1},e_2+e_{n+2})\). Define the flag space \(B_n=G_n\cdot(\ell_0,E_0)\), with action \(g(\ell,E)=(g\ell,gE)\). Here a flag consists of a line contained in a two-dimensional subspace on which \(q_n\) vanishes identically. Let \(K_n=\operatorname{SO}(n)\times\operatorname{SO}(2)\), acting separately on the first \(n\) and last two coordinates. Equip \(B_n\) with the probability measure \(\nu_n\) obtained by pushing normalized Haar measure on \(K_n\) forward under \(k\mapsto k(\ell_0,E_0)\).

A subgroup is Zariski dense in \(\operatorname{SO}(q_n)\) if every real polynomial in matrix entries vanishing on that subgroup vanishes on all of \(\operatorname{SO}(q_n)\). A discrete subgroup \(\Delta<G_n\) has infinite Haar covolume if \(\Delta\backslash G_n\) has infinite measure induced by Haar measure on \(G_n\). Its action on \((B_n,\nu_n)\) is ergodic if every measurable set invariant modulo null sets has measure zero or one.

Determine the least integer \(n\ge2\) for which there exist a discrete subgroup \(\Gamma<H_n\) with compact quotient \(\Gamma\backslash H_n\), and homomorphisms \(\rho_j:\Gamma\to G_n\) for \(j=1,2,\ldots\), such that \(\rho_j(\gamma)\to\gamma\) as matrices for every \(\gamma\in\Gamma\), while every image \(\rho_j(\Gamma)\) is discrete, Zariski dense in \(\operatorname{SO}(q_n)\), has infinite Haar covolume in \(G_n\), and acts ergodically on \((B_n,\nu_n)\).

If no such integer exists, give \(-1\) as the answer.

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


For a finite group \(G\), let \(\mathrm{Ho}(\mathrm{Sp}^G)\) be the stable homotopy category of genuine \(G\)-spectra indexed on a complete real \(G\)-universe, one containing infinitely many copies of every irreducible real \(G\)-representation. Call a \(G\)-spectrum finite if it belongs to the smallest full subcategory containing the orbit suspension spectra \(\Sigma_G^\infty(G/H)_+\), for all subgroups \(H\leq G\), and closed under finite direct sums, integer suspensions and desuspensions, cofibers, and retracts. Here \((G/H)_+\) is the orbit with a disjoint basepoint. For \(H\leq G\), write \(\operatorname{Res}_H^G\) for restriction and \([A,B]^H\) for stable \(H\)-equivariant maps. For \(n\in\mathbb Z\), let \(S^n\) be the integer suspension of the sphere spectrum, with trivial action, and define
\[
\pi_n^H(X)=[S^n,\operatorname{Res}_H^G X]^H.
\]
For every finite group \(G\), every pair of finite \(G\)-spectra \(X,Y\), and every map \(f\in[X,Y]^G\), if the homomorphism induced by postcomposition,
\[
\pi_n^H(f):\pi_n^H(X)\longrightarrow\pi_n^H(Y),
\]
is zero for every subgroup \(H\leq G\) and every integer \(n\), then \(f=0\).

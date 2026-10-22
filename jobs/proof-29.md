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


For a discrete group \(K\), let \(\mathbb{Q}K\) be the algebra of finite formal sums \(\sum_{g\in K}q_g g\), with \(q_g\in\mathbb{Q}\) and multiplication induced by the group law. Let \(\ell^2(K)\) be the Hilbert space of square-summable complex functions on \(K\), with canonical orthonormal basis \((\delta_g)_{g\in K}\). For a bounded operator \(T:(\ell^2(K))^r\to(\ell^2(K))^s\) commuting with left translations, put \(|T|=(T^*T)^{1/2}\). Define its spectral measure by \(\mu_T(B)=\sum_{j=1}^r\langle E_{|T|}(B)e_j,e_j\rangle\) for every Borel set \(B\subseteq[0,\infty)\), where \(E_{|T|}\) is the spectral projection measure of \(|T|\) and \(e_j\) has \(\delta_1\) in its \(j\)-th component and zero elsewhere. Define the kernel-omitting Fuglede--Kadison determinant by \[ D_K(T)=\exp\left(\int_{(0,\infty)}\log t\,d\mu_T(t)\right),\qquad \exp(-\infty)=0. \] For \(a=\sum_gq_g g\in\mathbb{Q}K\), right multiplication is the bounded operator determined by \(R_a\delta_h=\sum_gq_g\delta_{hg}\). For \(A=(a_{jk})\in M_{n\times m}(\mathbb{Q}K)\), define \(R_A:(\ell^2(K))^n\to(\ell^2(K))^m\) by \((R_Av)_k=\sum_{j=1}^nR_{a_{jk}}v_j\).

For every discrete residually finite group \(G\), every strictly descending chain \(G=G_0>G_1>G_2>\cdots\) of finite-index normal subgroups with \(\bigcap_{i=0}^{\infty}G_i=\{1\}\), every pair of positive integers \(n,m\), and every \(A\in M_{n\times m}(\mathbb{Q}G)\), let \(A_i\in M_{n\times m}(\mathbb{Q}(G/G_i))\) be obtained by applying \(g\mapsto gG_i\) to every entry of \(A\). Then \[ \lim_{i\to\infty}D_{G/G_i}(R_{A_i})=D_G(R_A). \] Here residually finite means that every nonidentity element of \(G\) is excluded by some finite-index normal subgroup.

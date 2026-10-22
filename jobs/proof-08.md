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


A central hyperplane arrangement in \(\mathbb{C}^d\) is a finite nonempty set \(\mathcal{A}=\{H_1,\ldots,H_n\}\) of distinct linear hyperplanes, where \(d,n\) are positive integers. Choose nonzero linear forms \(\ell_i\) with \(H_i=\ker\ell_i\). A circuit is an inclusion-minimal subset \(C\subseteq\{1,\ldots,n\}\) for which \(\{\ell_i:i\in C\}\) is linearly dependent. Let \(E=\bigwedge_{\mathbb{Q}}(e_1,\ldots,e_n)\), with each \(e_i\) of degree one. For \(C=\{i_1<\cdots<i_s\}\), set \(\partial e_C=\sum_{j=1}^s(-1)^{j-1}e_{i_1}\cdots\widehat{e_{i_j}}\cdots e_{i_s}\), where the hat denotes omission. Define the Orlik--Solomon algebra by \(\operatorname{OS}(\mathcal{A})=E/(\partial e_C:C\text{ is a circuit})\). A connected graded \(\mathbb{Q}\)-algebra \(A\) is Koszul if its augmentation module \(\mathbb{Q}=A/A_+\), where \(A_+=\bigoplus_{j>0}A_j\), has a graded free resolution whose module in homological degree \(i\) is generated in internal degree \(i\).

The intersection lattice \(L(\mathcal{A})\) consists of all intersections of subcollections of \(\mathcal{A}\), including the empty intersection \(\mathbb{C}^d\), ordered by reverse inclusion. Write \(\rho(X)=\operatorname{codim}_{\mathbb{C}^d}X\), and let \(X\vee Y\) and \(X\wedge Y\) denote the least upper bound and greatest lower bound in this order. An element \(X\) is modular if \(\rho(X)+\rho(Y)=\rho(X\vee Y)+\rho(X\wedge Y)\) for every \(Y\in L(\mathcal{A})\). Put \(r=\rho(\bigcap_{H\in\mathcal{A}}H)\). The lattice is supersolvable if it has a chain \(X_0<\cdots<X_r\) with \(\rho(X_i)=i\) and every \(X_i\) modular.

For every central hyperplane arrangement \(\mathcal{A}\) in every \(\mathbb{C}^d\), if \(\operatorname{OS}(\mathcal{A})\) is Koszul, then \(L(\mathcal{A})\) is supersolvable.

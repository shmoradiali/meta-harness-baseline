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


Let \(M\) be any smooth real three-dimensional manifold without boundary, and let \(T^{0,1}\subset\mathbb{C}TM:=TM\otimes_{\mathbb{R}}\mathbb{C}\) be a smooth complex line subbundle defining a CR structure, meaning that \(T^{0,1}_q\cap\overline{T^{0,1}_q}=\{0\}\) for every \(q\in M\) and the Lie bracket of any two smooth local sections of \(T^{0,1}\) is again a section of \(T^{0,1}\). Define the canonical bundle by
\[
K_q=\{\eta\in\Lambda^2T_q^*M\otimes_{\mathbb{R}}\mathbb{C}:\iota_v\eta=0\text{ for every }v\in T^{0,1}_q\},
\]
where \(\iota_v\) denotes contraction with \(v\). Suppose that \(K\) admits a smooth section \(\Omega\) satisfying \(\Omega_q\ne0\) for every \(q\in M\) and \(d\Omega=0\). Then for every \(p\in M\) there are an open neighborhood \(V\subset M\) of \(p\) and a smooth CR embedding \(F:V\to\mathbb{C}^2\). Here a smooth CR embedding is a smooth map \(F=(F_1,F_2)\) that is a homeomorphism onto its image, has real differential of rank three everywhere, and satisfies \(LF_1=LF_2=0\) for every smooth local section \(L\) of \(T^{0,1}|_V\).

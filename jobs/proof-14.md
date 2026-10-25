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


Let
\[
I=\begin{pmatrix}1&0\\0&1\end{pmatrix},\quad X=\begin{pmatrix}0&1\\1&0\end{pmatrix},\quad Y=\begin{pmatrix}0&-i\\i&0\end{pmatrix},\quad Z=\begin{pmatrix}1&0\\0&-1\end{pmatrix},
\]
where \(i^2=-1\). For each integer \(n\geq 1\), let \(\mathcal P_n=\{P_1\otimes\cdots\otimes P_n:P_j\in\{I,X,Y,Z\}\}\). For \(P=P_1\otimes\cdots\otimes P_n\), set \(|P|=\#\{j:P_j\neq I\}\). If \(A\) is a complex \(2^n\times 2^n\) matrix satisfying \(A=A^*\) and \(A^2=I^{\otimes n}\), where \(A^*\) denotes the conjugate transpose, define its real Pauli coefficients by \(\widehat A(P)=2^{-n}\operatorname{tr}(AP)\), so that \(A=\sum_{P\in\mathcal P_n}\widehat A(P)P\). Define
\[
H(A)=\sum_{P\in\mathcal P_n}\widehat A(P)^2\log_2\!\left(\frac{1}{\widehat A(P)^2}\right),\qquad
\mathcal I(A)=\sum_{P\in\mathcal P_n}|P|\widehat A(P)^2,
\]
with each zero-coefficient summand in \(H(A)\) interpreted as zero. There exists a real constant \(C>0\), independent of \(n\) and \(A\), such that every integer \(n\geq 1\) and every such matrix \(A\) satisfy \(H(A)\leq C\mathcal I(A)\).

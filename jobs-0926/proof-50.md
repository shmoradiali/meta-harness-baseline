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


For a prime power \(q\), put \(K=\mathbb F_q\) and \(E=\mathbb F_{q^5}\). A five-dimensional finite semifield over \(K\) means a five-dimensional \(K\)-vector space \(V\) with a \(K\)-bilinear multiplication \(*\), a multiplicative identity, and the property that \(x*y=0\) implies \(x=0\) or \(y=0\). Two multiplications \(*\) on \(V\) and \(\diamond\) on \(E\) are isotopic if there are additive bijections \(A,B,C:V\to E\) such that \(A(x)\diamond B(y)=C(x*y)\) for all \(x,y\in V\); the multiplication on \(E\) need not have an identity. For \(c\in E^\times\), define \(N_{E/K}(c)=c^{1+q+q^2+q^3+q^4}\). For \(s,t\in\{1,2,3,4\}\) with \(s\ne t\) and \(N_{E/K}(c)\ne1\), define the multiplication \(\mu_{c,s,t}(x,y)=xy-cx^{q^t}y^{q^s}\) on \(E\). There exists an integer \(Q\ge1\) such that, for every prime power \(q>Q\), every five-dimensional finite semifield over \(\mathbb F_q\) is isotopic either to ordinary field multiplication on \(\mathbb F_{q^5}\) or to one of the multiplications \(\mu_{c,s,t}\).

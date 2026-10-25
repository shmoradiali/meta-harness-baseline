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


For every real Banach space $X$ and every pair of maximally monotone set-valued operators $A,B:X\to 2^{X^*}$, the condition $\operatorname{dom}A\cap\operatorname{int}(\operatorname{dom}B)\ne\varnothing$ implies that $A+B$ is maximally monotone. Here $X^*$ is the continuous dual of $X$, $2^{X^*}$ denotes the collection of all subsets of $X^*$, including the empty set, and $\langle x,a\rangle=a(x)$ for $x\in X$ and $a\in X^*$. For an operator $T:X\to 2^{X^*}$, define $\operatorname{gra}T=\{(x,a)\in X\times X^*:a\in T(x)\}$ and $\operatorname{dom}T=\{x\in X:T(x)\ne\varnothing\}$. A subset $G\subseteq X\times X^*$ is monotone if $\langle x-y,a-b\rangle\ge0$ for every $(x,a),(y,b)\in G$. An operator is maximally monotone if its graph is monotone and is not properly contained in any other monotone subset of $X\times X^*$. The pointwise sum is $(A+B)(x)=\{a+b:a\in A(x),\ b\in B(x)\}$, and the interior is taken in the norm topology of $X$.

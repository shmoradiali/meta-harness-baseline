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


For \(a,b\in\mathbb R\) with \(0<a<b\), let \(A(a,b)=\{z\in\mathbb C:a<|z|<b\}\). A map \(h=u+iv\) is harmonic if \(u\) and \(v\) are real-valued \(C^2\) functions satisfying \(u_{xx}+u_{yy}=v_{xx}+v_{yy}=0\). For \(z=x+iy\), write \(h_z=(h_x-ih_y)/2\) and \(h_{\bar z}=(h_x+ih_y)/2\). An orientation-preserving homeomorphism \(h\) is called \(K\)-quasiconformal, where \(1\leq K<\infty\), if \(|h_{\bar z}|\leq (K-1)|h_z|/(K+1)\) almost everywhere. For every real \(K,s,S\) with \(1\leq K<\infty\), \(s>1\), and \(S>1\), every orientation-preserving harmonic \(K\)-quasiconformal homeomorphism \(h:A(1,s)\to A(1,S)\) onto the target annulus satisfies
\[
S\leq\frac{K+1}{2}s-\frac{K-1}{2s}\leq s^K.
\]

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


For a sequence of positive integers \((d_n)_{n\geq 1}\) and a nonprincipal ultrafilter \(\mathcal U\) on \(\mathbb N\), define the tracial ultraproduct
\[
\mathcal M_{\mathcal U}=\ell^\infty\bigl(\mathbb N,M_{d_n}(\mathbb C)\bigr)\big/\{(a_n):\lim_{n\to\mathcal U}\operatorname{tr}_{d_n}(a_n^*a_n)=0\},
\]
where the sequences in \(\ell^\infty\) are bounded in operator norm and \(\operatorname{tr}_{d_n}=d_n^{-1}\operatorname{Tr}\). Its trace is \(\operatorname{tr}_{\mathcal U}([(a_n)])=\lim_{n\to\mathcal U}\operatorname{tr}_{d_n}(a_n)\). Let \(\mathcal D_{\mathcal U}\) be the image of the bounded sequences of diagonal matrices, and let \(\mathcal S_{\mathcal U}\) be the group of elements represented by sequences of permutation matrices. A countable discrete group \(G\) is called sofic if, for some such choices, there is a homomorphism \(\sigma:G\to\mathcal S_{\mathcal U}\) satisfying \(\operatorname{tr}_{\mathcal U}(\sigma(g))=0\) for every \(g\neq 1\).

A probability-measure-preserving action \(G\curvearrowright(X,\mu)\) means an action by invertible measure-preserving transformations, modulo null sets, on a standard probability space. Write \(L^\infty(X,\mu)\rtimes G\) for its von Neumann crossed product in the regular representation, with canonical unitaries \(u_g\) satisfying \(u_gfu_g^*=f\circ g^{-1}\) and canonical trace \(\tau(\sum_g f_gu_g)=\int_X f_1\,d\mu\) on finite sums. Call this action sofic if, for some \((d_n)\) and \(\mathcal U\), there is a unital trace-preserving injective \(*\)-homomorphism
\[
\Theta:L^\infty(X,\mu)\rtimes G\longrightarrow\mathcal M_{\mathcal U}
\]
such that \(\Theta(L^\infty(X,\mu))\subseteq\mathcal D_{\mathcal U}\) and \(\Theta(u_g)\in\mathcal S_{\mathcal U}\) for every \(g\in G\).

For every countable discrete sofic group \(G\), every standard probability space \((X,\mu)\), and every probability-measure-preserving action \(G\curvearrowright(X,\mu)\), the action is sofic.

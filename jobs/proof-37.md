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


Work in the two-sorted language of second-order arithmetic, with number variables, set variables, membership, and the arithmetic symbols \(0,1,+,\cdot,<\) and exponentiation, using classical two-sorted first-order deduction. A formula is arithmetical if it has no bound set variables; free set parameters are permitted. Let \(\mathsf{ACA}_0\) be the theory consisting of the basic arithmetic axioms, set extensionality, induction for arithmetical formulas with parameters, and arithmetical comprehension: for every arithmetical formula \(\psi(m)\), possibly with number and set parameters and with \(X\) not free, the axiom \(\exists X\,\forall m\,[m\in X\leftrightarrow\psi(m)]\). For \(k\geq 1\), a \(\Sigma^1_k\) formula has \(k\) alternating blocks of set quantifiers, beginning existentially, followed by an arithmetical matrix; a \(\Pi^1_k\) formula is defined similarly with an initial universal block. Vacuous quantifiers are permitted. A finitely axiomatizable \(\Pi^1_2\) theory is one admitting a finite axiomatization by \(\Pi^1_2\) sentences.

Fix a standard effective Godel coding of formulas and proofs. For a finitely axiomatized theory \(T\), write \(\operatorname{Pr}_T\) for its arithmetized provability predicate. For a formula class \(\Gamma\), define
\[
\Gamma\text{-}\mathsf{RFN}^{-}(T)=\left\{\forall\vec x\,[\operatorname{Pr}_T(\ulcorner\varphi(\dot{\vec x})\urcorner)\to\varphi(\vec x)]:\varphi\in\Gamma\text{ has no free set variables}\right\},
\]
where \(\vec x\) lists all free number variables and the dots indicate substitution of their numerals into the coded formula. Define
\[
\Gamma\text{-}\mathsf{RFN}^{--}(T)=\left\{\operatorname{Pr}_T(\ulcorner\sigma\urcorner)\to\sigma:\sigma\in\Gamma\text{ is a sentence}\right\}.
\]
Adding a schema means adding all its instances, and proving a schema means proving every instance. Consistency means that \(0=1\) is not derivable.

For every integer \(n\geq 1\) and every finitely axiomatizable \(\Pi^1_2\) theory \(T\) extending \(\mathsf{ACA}_0\), if
\[
T+\Sigma^1_{n+1}\text{-}\mathsf{RFN}^{-}(T)
\]
is consistent, then
\[
T+\Sigma^1_{n+1}\text{-}\mathsf{RFN}^{-}(T)
\nvdash\Pi^1_{n+1}\text{-}\mathsf{RFN}^{--}(T).
\]

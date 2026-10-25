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


Assume \(\mathsf{P}\ne\mathsf{NP}\), where \(\mathsf{P}\) and \(\mathsf{NP}\) are the classes of decision problems solvable in deterministic and nondeterministic polynomial time, respectively. All graphs are finite, undirected, and simple, and \(\mathbb{N}=\{0,1,2,\ldots\}\). A separation of a graph \(G\) is a pair \((A,B)\) of subsets of \(V(G)\) such that \(A\cup B=V(G)\) and no edge joins \(A\setminus B\) to \(B\setminus A\). Its order is \(|A\cap B|\). For \(q,k\in\mathbb{N}\), call \(G\) \((q,k)\)-unbreakable if every separation of order at most \(k\) satisfies \(\min\{|A\setminus B|,|B\setminus A|\}\le q\).

Let \(\mathsf{CMSO}_2\) be monadic second-order logic on graphs with variables for vertices, edges, vertex subsets, and edge subsets; equality, adjacency, incidence, and set-membership predicates; Boolean connectives and quantification over these variables; and predicates \(|X|\equiv r\pmod m\), where \(m\ge1\) and \(0\le r<m\) are integer constants. A sentence has no free variables, and \(G\models\phi\) means that \(G\) satisfies the sentence \(\phi\). Use a fixed effective finite-string encoding of sentences. Testing a fixed sentence on a graph class means deciding whether \(G\models\phi\) by a deterministic algorithm that is required to be correct on every input graph in that class. Write \(n=\max\{2,|V(G)|\}\).

There exists a total computable map \(F\) from pairs consisting of a \(\mathsf{CMSO}_2\) sentence and an element of \(\mathbb{N}\) to \(\mathbb{N}\) having the following property: for every \(\mathsf{CMSO}_2\) sentence \(\phi\), every \(k\in\mathbb{N}\), and every real \(d>4\), if \(\phi\) can be tested on \((F(\phi,k),k)\)-unbreakable graphs in time \(O(n^d)\), then \(\phi\) can be tested on all graphs in time \(O(n^d)\). The algorithms and the constants in these bounds may depend on the fixed parameters \(\phi,k,d\); no uniform procedure for obtaining the testing algorithms is required.

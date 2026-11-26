#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <map>
#include <queue>
#include <stdexcept>
#include <string>
#include <vector>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include "guaranteed.h"
#include "dag_potential.h"

using i64 = int64_t;
static constexpr i64 INF = std::numeric_limits<i64>::max();

// Input is line-oriented DIMACS. mmap avoids a second copy of the text.
struct Input {
    int fd;
    size_t size;
    const char *data, *p, *end;
    explicit Input(const char *name) {
        fd = open(name, O_RDONLY);
        if (fd < 0) throw std::runtime_error("cannot open input");
        struct stat st;
        if (fstat(fd, &st)) throw std::runtime_error("cannot stat input");
        size = st.st_size;
        data = size ? static_cast<const char*>(mmap(nullptr, size, PROT_READ, MAP_PRIVATE, fd, 0)) : nullptr;
        if (size && data == MAP_FAILED) throw std::runtime_error("cannot map input");
        p = data; end = data + size;
    }
    ~Input() { if (size) munmap(const_cast<char*>(data), size); close(fd); }
    inline void space() { while (p < end && (*p == ' ' || *p == '\t' || *p == '\r')) ++p; }
    inline i64 integer() {
        space(); bool neg = p < end && *p == '-';
        if (p < end && (*p == '-' || *p == '+')) ++p;
        i64 x = 0;
        while (p < end && *p >= '0' && *p <= '9') x = x*10 + (*p++ - '0');
        return neg ? -x : x;
    }
    inline void line_end() { while (p < end && *p != '\n') ++p; if (p < end) ++p; }
};

struct Arc { int to; int32_t w; };
struct Raw { int from, to; int32_t w; };
struct Graph {
    int n = 0, source = 0;
    bool has_negative = false;
    std::vector<size_t> first;
    std::vector<Arc> arcs;
    explicit Graph(const char *filename) {
        std::vector<Raw> raw;
        {
            Input in(filename);
            while (in.p < in.end) {
                in.space();
                if (in.p == in.end) break;
                if (*in.p == '\n') { ++in.p; continue; }
                char tag = *in.p++;
                if (tag == 'p') {
                    in.space();
                    while (in.p < in.end && *in.p != ' ' && *in.p != '\t' && *in.p != '\n') ++in.p;
                    n = static_cast<int>(in.integer());
                    size_t m = static_cast<size_t>(in.integer());
                    raw.reserve(m); first.assign(size_t(n)+1, 0);
                } else if (tag == 'n') {
                    source = static_cast<int>(in.integer()) - 1;
                } else if (tag == 'a') {
                    int u = static_cast<int>(in.integer()) - 1;
                    int v = static_cast<int>(in.integer()) - 1;
                    int32_t w = static_cast<int32_t>(in.integer());
                    raw.push_back({u,v,w}); ++first[size_t(u)+1];
                    has_negative |= w < 0;
                }
                in.line_end();
            }
        }
        for (int u=0; u<n; ++u) first[u+1] += first[u];
        arcs.resize(raw.size());
        auto cursor = first;
        for (const Raw &e : raw) arcs[cursor[e.from]++] = {e.to,e.w};
    }
};

struct Output {
    FILE *f;
    char buf[1<<16];
    size_t used = 0;
    explicit Output(const char *name) : f(fopen(name,"wb")) { if (!f) throw std::runtime_error("cannot open output"); }
    ~Output() { flush(); fclose(f); }
    void flush() { if (used) fwrite(buf,1,used,f); used=0; }
    void word(const char *s) { while (*s) { if (used == sizeof(buf)) flush(); buf[used++]=*s++; } }
    void integer(i64 x) {
        char t[32]; int k=0;
        uint64_t y;
        if (x<0) { word("-"); y=uint64_t(-(x+1))+1; } else y=x;
        do { t[k++]='0'+y%10; y/=10; } while(y);
        if (used+k+1 >= sizeof(buf)) flush();
        while(k) buf[used++]=t[--k];
        buf[used++]='\n';
    }
    void distances(const std::vector<i64> &d) { word("distances\n"); for (i64 x:d) if(x==INF) word("inf\n"); else integer(x); }
    void cycle(const std::vector<int> &c) { word("negative-cycle\n"); for (int u:c) integer(i64(u)+1); }
};

// Indexed 4-heap: at most n live items, including with arbitrarily many
// parallel arcs. Thus each decrease/pop is O(log n), not O(log m).
template<class Distance> class MinHeap {
    const std::vector<Distance> &key;
    std::vector<int> heap, position;
    bool less(int a,int b) const { return key[a]<key[b] || (key[a]==key[b] && a<b); }
public:
    explicit MinHeap(const std::vector<Distance> &d) : key(d),position(d.size(),-1) { heap.reserve(d.size()); }
    bool empty() const { return heap.empty(); }
    void update(int v) {
        int at=position[v];
        if(at<0) { at=heap.size();heap.push_back(v); }
        while(at>0) {
            int parent=(at-1)/4;
            if(!less(v,heap[parent]))break;
            heap[at]=heap[parent];position[heap[at]]=at;at=parent;
        }
        heap[at]=v;position[v]=at;
    }
    int pop() {
        int root=heap[0],last=heap.back();heap.pop_back();position[root]=-1;
        if(heap.empty())return root;
        int at=0,size=heap.size();
        while(4*int64_t(at)+1<size) {
            int first=4*at+1,best=first;
            int stop=int(std::min(int64_t(first)+4,int64_t(size)));
            for(int c=first+1;c<stop;++c)if(less(heap[c],heap[best]))best=c;
            if(!less(heap[best],last))break;
            heap[at]=heap[best];position[heap[at]]=at;at=best;
        }
        heap[at]=last;position[last]=at;
        return root;
    }
};

// All predecessor arcs are real, reachable arcs. Only return an explicitly
// verified simple negative cycle; counters alone never certify a cycle.
static std::vector<int> predecessor_cycle(const std::vector<int> &pred,
                                         const std::vector<int32_t> &pw,
                                         const std::vector<int> &vertices) {
    std::vector<uint8_t> color(pred.size(),0);
    std::vector<int> path;
    for (int root : vertices) {
        if (color[root]) continue;
        int v=root; path.clear();
        while (v>=0 && color[v]==0) { color[v]=1; path.push_back(v); v=pred[v]; }
        if (v>=0 && color[v]==1) {
            std::vector<int> cycle;
            __int128 sum=0;
            int u=v;
            do { cycle.push_back(u); sum+=pw[u]; u=pred[u]; } while (u!=v);
            if (sum<0) { std::reverse(cycle.begin(),cycle.end()); return cycle; }
        }
        for (int u:path) color[u]=2;
    }
    return {};
}

static void dijkstra(const Graph &g, std::vector<i64> &d) {
    d.assign(g.n,INF); d[g.source]=0;
    MinHeap<i64> heap(d);heap.update(g.source);
    while (!heap.empty()) {
        int u=heap.pop();i64 du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j) {
            const auto &e=g.arcs[j];
            i64 nd=du+e.w;
            if(nd<d[e.to]) { d[e.to]=nd;heap.update(e.to); }
        }
    }
}

// A certified feasible potential makes d[v]-phi[v] a Dijkstra key. Keep
// labels in ORIGINAL units: ordinary edge relaxation then needs only one
// signed64 addition, and the potential is accessed only on improvements.
// Potentials here are all-source DAG distances, hence in [-(n-1)*2^31,0].
// A settled source path has at most n-1 arcs; even a candidate n-arc walk
// plus this potential offset fits signed64 for int-indexed n.
static void potential_dijkstra(const Graph &g,const std::vector<i64> &phi,
                               std::vector<i64> &d) {
    d.assign(g.n,INF);d[g.source]=0;
    std::vector<i64> key(g.n);
    key[g.source]=-phi[g.source];
    MinHeap<i64> heap(key);heap.update(g.source);
    while(!heap.empty()) {
        int u=heap.pop();i64 du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j) {
            const Arc &e=g.arcs[j];i64 nd=du+e.w;
            if(nd<d[e.to]) { d[e.to]=nd;key[e.to]=nd-phi[e.to];heap.update(e.to); }
        }
    }
}

// A small-label-first label-correcting pass, strictly bounded by edge work.
// Arithmetic is checked before updates: negative-cycle walks need not fit i64.
static bool bounded_queue(const Graph &g, const std::vector<int> &vertices,
                          size_t reachable_edges, std::vector<i64> &d,
                          std::vector<int> &cycle) {
    const uint64_t limit = 32ULL*(reachable_edges+vertices.size()+1);
    const uint64_t check_stride=reachable_edges+vertices.size()+1;
    uint64_t work=0, next_check=check_stride;
    std::vector<int> pred(g.n,-1), q(vertices.size()+1);
    std::vector<int32_t> pw(g.n,0);
    std::vector<uint8_t> inq(g.n,0);
    size_t head=0,tail=0,cap=q.size();
    auto push_back=[&](int v) { q[tail]=v; if(++tail==cap)tail=0;inq[v]=1; };
    auto push_front=[&](int v) { if(head==0)head=cap; q[--head]=v;inq[v]=1; };
    d.assign(g.n,INF); d[g.source]=0; push_back(g.source);
    while(head!=tail) {
        int u=q[head];if(++head==cap)head=0;inq[u]=0;
        ++work;
        i64 du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j) {
            if(++work>limit) return false;
            const Arc &e=g.arcs[j];
            __int128 candidate=__int128(du)+e.w;
            if(candidate<std::numeric_limits<i64>::min() || candidate>=INF) return false;
            i64 nd=static_cast<i64>(candidate);
            if(nd<d[e.to]) {
                d[e.to]=nd;pred[e.to]=u;pw[e.to]=e.w;
                if(!inq[e.to]) {
                    if(head!=tail && nd<d[q[head]]) push_front(e.to);
                    else push_back(e.to);
                }
            }
        }
        if(work>=next_check) {
            cycle=predecessor_cycle(pred,pw,vertices);
            if(!cycle.empty()) return true;
            next_check=work+check_stride;
        }
    }
    return true;
}

// Goldberg--Radzik style admissible-graph sweeps. Labels stay fixed during
// DFS, then arcs are relaxed in reverse finish order. Zero-cost admissible
// cycles are harmless; a DFS back edge with a strict finite inequality
// certifies a negative cycle, whose weight we also check explicitly.
// This is only a heuristic fast path: every loop consumes a linear work cap.
static bool bounded_topological(const Graph &g,const std::vector<int> &vertices,
                                size_t reachable_edges,std::vector<i64> &d,
                                std::vector<int> &cycle) {
    const uint64_t limit=64ULL*(reachable_edges+vertices.size()+1);
    uint64_t work=0;
    std::vector<uint8_t> state(g.n,0); // idle, active, DFS, finished
    std::vector<size_t> current(g.n);
    std::vector<int> parent(g.n,-1),strict_depth(g.n,0),active,stack,finished;
    std::vector<int32_t> parent_weight(g.n);
    active.reserve(vertices.size());stack.reserve(vertices.size());finished.reserve(vertices.size());
    d.assign(g.n,INF);d[g.source]=0;active.push_back(g.source);state[g.source]=1;
    while(!active.empty()) {
        if(++work>limit)return false;
        finished.clear();
        while(!active.empty()) {
            if(++work>limit)return false;
            int root=active.back();active.pop_back();
            if(state[root]!=1)continue;
            bool violated=false;
            for(size_t j=g.first[root];j<g.first[root+1];++j) {
                if(++work>limit)return false;
                const Arc &e=g.arcs[j];
                if(d[root]!=INF && __int128(d[root])+e.w<d[e.to]) { violated=true;break; }
            }
            if(!violated) { state[root]=0;continue; }
            state[root]=2;current[root]=g.first[root];strict_depth[root]=0;parent[root]=-1;
            stack.push_back(root);
            while(!stack.empty()) {
                if(++work>limit)return false;
                int u=stack.back();
                if(current[u]==g.first[u+1]) {
                    stack.pop_back();state[u]=3;finished.push_back(u);continue;
                }
                const Arc &e=g.arcs[current[u]++];
                bool finite=d[u]!=INF;
                __int128 nd=finite ? __int128(d[u])+e.w : __int128(INF);
                if(nd>d[e.to])continue;
                if(state[e.to]<2) {
                    state[e.to]=2;current[e.to]=g.first[e.to];parent[e.to]=u;parent_weight[e.to]=e.w;
                    strict_depth[e.to]=strict_depth[u]+(finite && nd<d[e.to]);
                    stack.push_back(e.to);
                } else if(state[e.to]==2 && finite && d[e.to]!=INF &&
                          strict_depth[u]-strict_depth[e.to]+(nd<d[e.to])>0) {
                    __int128 total=e.w;cycle.clear();int v=u;
                    while(v!=e.to) {
                        if(++work>limit)return false;
                        cycle.push_back(v);total+=parent_weight[v];v=parent[v];
                    }
                    cycle.push_back(v);
                    if(total<0) { std::reverse(cycle.begin(),cycle.end());return true; }
                    cycle.clear();
                }
            }
        }
        for(size_t k=finished.size();k>0;--k) {
            if(++work>limit)return false;
            int u=finished[k-1];state[u]=0;
            if(d[u]==INF)continue;
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                if(++work>limit)return false;
                const Arc &e=g.arcs[j];__int128 nd=__int128(d[u])+e.w;
                if(nd<std::numeric_limits<i64>::min() || nd>=INF)return false;
                if(nd<d[e.to]) {
                    d[e.to]=i64(nd);
                    if(state[e.to]==0) { state[e.to]=1;active.push_back(e.to); }
                }
            }
        }
    }
    // A deterministic certificate protects the less usual admissible sweeps.
    if(d[g.source]!=0)return false;
    for(int u:vertices) {
        if(d[u]==INF)return false;
        for(size_t j=g.first[u];j<g.first[u+1];++j)
            if(__int128(d[u])+g.arcs[j].w<d[g.arcs[j].to])return false;
    }
    return true;
}

int main(int argc,char **argv) {
    try {
        if(argc!=3) return 2;
        Graph g(argv[1]);
        Output output(argv[2]);
        std::vector<i64> d;
        if(!g.has_negative) { dijkstra(g,d);output.distances(d);return 0; }

        // Source reachability also filters irrelevant negative cycles.
        std::vector<uint8_t> seen(g.n,0);
        std::vector<size_t> indegree(g.n,0);
        std::vector<int> reachable;reachable.reserve(g.n);
        reachable.push_back(g.source);seen[g.source]=1;
        size_t reachable_edges=0;bool reachable_negative=false;
        for(size_t at=0;at<reachable.size();++at) {
            int u=reachable[at];
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];++reachable_edges;++indegree[e.to];
                if(e.w<0) {
                    reachable_negative=true;
                    if(e.to==u) { output.cycle({u});return 0; }
                }
                if(!seen[e.to]) { seen[e.to]=1;reachable.push_back(e.to); }
            }
        }
        if(!reachable_negative) { dijkstra(g,d);output.distances(d);return 0; }
        std::vector<int> topological;topological.reserve(reachable.size());
        for(int u:reachable) if(!indegree[u])topological.push_back(u);
        for(size_t at=0;at<topological.size();++at) {
            int u=topological[at];
            for(size_t j=g.first[u];j<g.first[u+1];++j)
                if(--indegree[g.arcs[j].to]==0)topological.push_back(g.arcs[j].to);
        }
        if(topological.size()==reachable.size()) {
            d.assign(g.n,INF);d[g.source]=0;
            for(int u:topological) {
                for(size_t j=g.first[u];j<g.first[u+1];++j) {
                    const Arc &e=g.arcs[j];
                    i64 nd=d[u]+e.w;
                    if(nd<d[e.to])d[e.to]=nd;
                }
            }
            output.distances(d);return 0;
        }
        std::vector<int> cycle;
#ifndef FORCE_GUARANTEED
#ifndef DISABLE_DAG_POTENTIAL
        std::vector<i64> dag_phi;
        if(certified_dag_potential(g,reachable,dag_phi,cycle)) {
            if(!cycle.empty())output.cycle(cycle);
            else { potential_dijkstra(g,dag_phi,d);output.distances(d); }
            return 0;
        }
#endif
        if(bounded_topological(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(cycle);else output.distances(d);
            return 0;
        }
#ifndef FORCE_TOPOLOGICAL
        if(bounded_queue(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(cycle);else output.distances(d);
            return 0;
        }
#endif
#endif
        // The heuristic did not finish. Discard its labels and use the
        // guaranteed Las Vegas scaling/decomposition algorithm.
        std::vector<int> local(g.n,-1);
        for(size_t i=0;i<reachable.size();++i)local[reachable[i]]=i;
        guaranteed::Graph h;
        h.n=reachable.size();h.edges.reserve(reachable_edges);
        for(int u:reachable) {
            // Comparison keys are vertex IDs: O(log n), independent of m.
            // Only shortest parallel arcs can affect distances or cycles.
            std::map<int,int32_t> minimum;
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];auto [it,inserted]=minimum.emplace(local[e.to],e.w);
                if(!inserted && e.w<it->second)it->second=e.w;
            }
            for(auto [v,w]:minimum)h.edges.push_back({local[u],v,w});
        }
        auto phi=guaranteed::feasible_potential_or_cycle(h,cycle);
        if(!cycle.empty()) {
            for(int &u:cycle)u=reachable[u];
            output.cycle(cycle);return 0;
        }
        using Wide = guaranteed::Weight;
        std::vector<Wide> dist(reachable.size());
        MinHeap<Wide> heap(dist);
        std::vector<uint8_t> finite(reachable.size(),0);
        int source=local[g.source];finite[source]=1;dist[source]=0;heap.update(source);
        while(!heap.empty()) {
            int lu=heap.pop();Wide du=dist[lu];
            int u=reachable[lu];
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];int v=local[e.to];
                Wide nd=du+Wide(e.w)+phi[lu]-phi[v];
                if(!finite[v] || nd<dist[v]) { finite[v]=1;dist[v]=nd;heap.update(v); }
            }
        }
        d.assign(g.n,INF);
        for(size_t i=0;i<reachable.size();++i)d[reachable[i]]=(dist[i]-phi[source]+phi[i]).convert_to<i64>();
        output.distances(d);
        return 0;
    } catch(const std::exception &e) { fprintf(stderr,"solver: %s\n",e.what());return 1; }
}

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <map>
#include <stdexcept>
#include <vector>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include "graph_types.h"
#include "natural.h"
#include "guaranteed.h"
#include "dag_potential.h"

static constexpr Cost INF = Cost(1) << 120;

// External counts/labels are unbounded; only stored, compressed IDs are native.
struct Input {
    int fd;
    size_t size;
    const char *data, *p, *end;
    explicit Input(const char *name) {
        fd=open(name,O_RDONLY);
        if(fd<0)throw std::runtime_error("cannot open input");
        struct stat st;
        if(fstat(fd,&st))throw std::runtime_error("cannot stat input");
        size=static_cast<size_t>(st.st_size);
        data=size?static_cast<const char*>(mmap(nullptr,size,PROT_READ,MAP_PRIVATE,fd,0)):nullptr;
        if(size && data==MAP_FAILED)throw std::runtime_error("cannot map input");
        p=data;end=size?data+size:data;
    }
    ~Input(){if(size)munmap(const_cast<char*>(data),size);close(fd);}
    void space(){while(p<end && (*p==' ' || *p=='\t' || *p=='\r'))++p;}
    Natural natural(){
        space();if(p<end && *p=='+')++p;
        Natural x;bool digit=false;
        while(p<end && *p>='0' && *p<='9'){
            unsigned d=unsigned(*p++-'0');digit=true;
            x.append_digit(d);
        }
        if(!digit)throw std::runtime_error("missing DIMACS integer");
        return x;
    }
    int32_t length(){
        space();bool negative=p<end && *p=='-';
        if(p<end && (*p=='-' || *p=='+'))++p;
        const uint64_t limit=negative?2147483648ULL:2147483647ULL;
        uint64_t x=0;bool digit=false;
        while(p<end && *p>='0' && *p<='9'){
            unsigned d=unsigned(*p++-'0');digit=true;
            if(x>(limit-d)/10)throw std::runtime_error("arc length outside int32");
            x=x*10+d;
        }
        if(!digit)throw std::runtime_error("missing arc length");
        return static_cast<int32_t>(negative?-int64_t(x):int64_t(x));
    }
    void line_end(){while(p<end && *p!='\n')++p;if(p<end)++p;}
};

struct Arc{Vertex to;int32_t w;};
// These are already native internal IDs, never external DIMACS labels.
struct StoredRaw{Vertex from,to;int32_t w;};
struct Graph{
    Vertex n=0,source=0; // Internal count/indices, native64 throughout.
    Natural declared_n;
    bool dense=true,has_negative=false;
    std::vector<Natural> original; // Sorted unbounded labels in sparse mode.
    std::vector<Vertex> first;
    std::vector<Arc> arcs;
    Natural label(Vertex v)const{return dense?Natural(v)+1:original[v];}
    explicit Graph(const char*filename){
        std::vector<StoredRaw> raw;
        Natural source_label=1,declared_m;
        std::map<Natural,Vertex> rank;
        auto intern=[&](const Natural& label){
            auto it=rank.lower_bound(label);
            if(it!=rank.end() && it->first==label)return it->second;
            // Ranks count allocated map entries, not declared vertices.
            if(rank.size()==NO_VERTEX || rank.size()==rank.max_size())
                throw std::length_error("unaddressable stored vertex set");
            Vertex index=rank.size();
            return rank.emplace_hint(it,label,index)->second;
        };
        {
            Input in(filename);
            while(in.p<in.end){
                in.space();if(in.p==in.end)break;
                if(*in.p=='\n'){++in.p;continue;}
                char tag=*in.p++;
                if(tag=='p'){
                    in.space();while(in.p<in.end && *in.p!=' ' && *in.p!='\t' && *in.p!='\n')++in.p;
                    declared_n=in.natural();declared_m=in.natural();
                    if(declared_n.is_zero())throw std::runtime_error("zero vertex count");
                    // Choose a representation using exact density arithmetic.
                    // Conversion is permitted only after establishing range.
                    dense=declared_n<NO_VERTEX && declared_n<first.max_size() &&
                          declared_n<=std::max(Natural(65536),declared_m+declared_m+1);
                    // M is unbounded too. This is just a capacity hint, bounded
                    // by the actual mapped input and the container's capacity.
                    if(declared_m.fits_u64() && declared_m.u64()<=in.size/8+1 &&
                       declared_m.u64()<=raw.max_size())
                        raw.reserve(static_cast<size_t>(declared_m.u64()));
                }else if(tag=='n')source_label=in.natural();
                else if(tag=='a'){
                    Natural u=in.natural(),v=in.natural();int32_t w=in.length();
                    if(u.is_zero() || v.is_zero() || u>declared_n || v>declared_n)
                        throw std::runtime_error("vertex out of range");
                    if(dense){
                        // 1<=u,v<=declared_n<NO_VERTEX proves both conversions.
                        raw.push_back({static_cast<Vertex>(u.u64()-1),static_cast<Vertex>(v.u64()-1),w});
                    }else{
                        Vertex from=intern(u),to=intern(v);raw.push_back({from,to,w});
                    }
                    has_negative|=w<0;
                }
                in.line_end();
            }
        }
        if(declared_n.is_zero() || source_label.is_zero() || source_label>declared_n)
            throw std::runtime_error("source out of range");
        // Storage choice depends on density, not an instance identifier. Sparse
        // graphs may declare billions of isolated vertices in a tiny input.
        // Only arc endpoints and the source need graph data; missing IDs are
        // exactly isolated and their infinities are streamed during output.
        if(dense){
            n=static_cast<Vertex>(declared_n.u64());source=static_cast<Vertex>(source_label.u64()-1);
        }else{
            Vertex source_rank=intern(source_label);
            std::vector<Vertex> remap(rank.size());
            original.reserve(rank.size());
            for(const auto&[id,index]:rank){remap[index]=original.size();original.push_back(id);}
            n=original.size();source=remap[source_rank];
            for(StoredRaw&e:raw){e.from=remap[e.from];e.to=remap[e.to];}
        }
        if(n==NO_VERTEX || n>=first.max_size())throw std::length_error("unaddressable stored CSR");
        first.assign(n+1,0);
        for(const StoredRaw&e:raw)++first[e.from+1];
        for(Vertex u=0;u<n;++u)first[u+1]+=first[u];
        arcs.resize(raw.size());auto cursor=first;
        for(const StoredRaw&e:raw)arcs[cursor[e.from]++]={e.to,e.w};
    }
};

struct Output{
    FILE*f;char buf[1<<16],inf_block[1<<16];size_t used=0;
    explicit Output(const char*name):f(fopen(name,"wb")){
        if(!f)throw std::runtime_error("cannot open output");
        for(size_t i=0;i<sizeof(inf_block);i+=4)memcpy(inf_block+i,"inf\n",4);
    }
    ~Output(){flush();fclose(f);}
    void flush(){if(used)fwrite(buf,1,used,f);used=0;}
    void word(const char*s){while(*s){if(used==sizeof(buf))flush();buf[used++]=*s++;}}
    void integer(Cost x){
        char t[48];size_t k=0;Work y;
        if(x<0){word("-");y=Work(-(x+1))+1;}else y=Work(x);
        do{t[k++]=char('0'+y%10);y/=10;}while(y);
        if(used+k+1>=sizeof(buf))flush();
        while(k)buf[used++]=t[--k];
        buf[used++]='\n';
    }
    void infinities_small(uint64_t count){
        if(count<=sizeof(buf)/4){while(count){word("inf\n");--count;}return;}
        flush();
        while(count){
            size_t amount=static_cast<size_t>(std::min<uint64_t>(count,sizeof(inf_block)/4));
            fwrite(inf_block,4,amount,f);count-=amount;
        }
    }
    void infinities(Natural count){
        if(!count.fits_u64()){
            flush();
            while(!count.fits_u64()){
                fwrite(inf_block,4,sizeof(inf_block)/4,f);
                count-=sizeof(inf_block)/4;
            }
        }
        infinities_small(count.u64());
    }
    void distances(const Graph&g,const std::vector<Cost>&d){
        word("distances\n");
        if(g.dense){for(Cost x:d)if(x==INF)word("inf\n");else integer(x);return;}
        Natural previous;
        for(Vertex u=0;u<g.n;++u){
            const Natural& id=g.original[u];infinities(id-previous-1);
            if(d[u]==INF)word("inf\n");else integer(d[u]);previous=id;
        }
        infinities(g.declared_n-previous);
    }
    void cycle(const Graph&g,const std::vector<Vertex>&c){
        word("negative-cycle\n");
        for(Vertex u:c){const std::string id=g.label(u).str();word(id.c_str());word("\n");}
    }
};

// Heap indices and positions are native64, with an unsigned sentinel. Child
// multiplication is performed only after proving the child is in range.
template<class Distance>class MinHeap{
    const std::vector<Distance>&key;
    std::vector<Vertex>heap,position;
    bool less(Vertex a,Vertex b)const{return key[a]<key[b] || (key[a]==key[b] && a<b);}
public:
    explicit MinHeap(const std::vector<Distance>&d):key(d),position(d.size(),NO_VERTEX){heap.reserve(d.size());}
    bool empty()const{return heap.empty();}
    void update(Vertex v){
        Vertex at=position[v];if(at==NO_VERTEX){at=heap.size();heap.push_back(v);}
        while(at){Vertex parent=(at-1)/4;if(!less(v,heap[parent]))break;heap[at]=heap[parent];position[heap[at]]=at;at=parent;}
        heap[at]=v;position[v]=at;
    }
    Vertex pop(){
        Vertex root=heap[0],last=heap.back();heap.pop_back();position[root]=NO_VERTEX;
        if(heap.empty())return root;
        Vertex at=0,count=heap.size();
        while(count>1 && at<=(count-2)/4){
            Vertex first=4*at+1,best=first,stop=first+std::min(Vertex(4),count-first);
            for(Vertex c=first+1;c<stop;++c)if(less(heap[c],heap[best]))best=c;
            if(!less(heap[best],last))break;
            heap[at]=heap[best];position[heap[at]]=at;at=best;
        }
        heap[at]=last;position[last]=at;return root;
    }
};

// All predecessor arcs are real, reachable arcs. Only return an explicitly
// verified simple negative cycle; counters alone never certify a cycle.
static std::vector<Vertex> predecessor_cycle(const std::vector<Vertex> &pred,
                                         const std::vector<int32_t> &pw,
                                         const std::vector<Vertex> &vertices) {
    std::vector<uint8_t> color(pred.size(),0);
    std::vector<Vertex> path;
    for (Vertex root : vertices) {
        if (color[root]) continue;
        Vertex v=root; path.clear();
        while (v!=NO_VERTEX && color[v]==0) { color[v]=1; path.push_back(v); v=pred[v]; }
        if (v!=NO_VERTEX && color[v]==1) {
            std::vector<Vertex> cycle;
            __int128 sum=0;
            Vertex u=v;
            do { cycle.push_back(u); sum+=pw[u]; u=pred[u]; } while (u!=v);
            if (sum<0) { std::reverse(cycle.begin(),cycle.end()); return cycle; }
        }
        for (Vertex u:path) color[u]=2;
    }
    return {};
}

static void dijkstra(const Graph &g, std::vector<Cost> &d) {
    d.assign(g.n,INF); d[g.source]=0;
    MinHeap<Cost> heap(d);heap.update(g.source);
    while (!heap.empty()) {
        Vertex u=heap.pop();Cost du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j) {
            const auto &e=g.arcs[j];
            Cost nd=du+e.w;
            if(nd<d[e.to]) { d[e.to]=nd;heap.update(e.to); }
        }
    }
}

// A certified feasible potential makes d[v]-phi[v] a Dijkstra key. Keep
// labels in ORIGINAL units: ordinary edge relaxation then needs only one
// signed128 addition, and the potential is accessed only on improvements.
// Potentials here are all-source DAG distances, hence in [-(n-1)*2^31,0].
// A settled source path has at most n-1 arcs; even a candidate n-arc walk
// plus this potential offset fits signed128 for native64 vertex counts.
static void potential_dijkstra(const Graph &g,const std::vector<Cost> &phi,
                               std::vector<Cost> &d) {
    d.assign(g.n,INF);d[g.source]=0;
    std::vector<Cost> key(g.n);
    key[g.source]=-phi[g.source];
    MinHeap<Cost> heap(key);heap.update(g.source);
    while(!heap.empty()) {
        Vertex u=heap.pop();Cost du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j) {
            const Arc &e=g.arcs[j];Cost nd=du+e.w;
            if(nd<d[e.to]) { d[e.to]=nd;key[e.to]=nd-phi[e.to];heap.update(e.to); }
        }
    }
}

// A small-label-first label-correcting pass, strictly bounded by edge work.
// Walks are capped by charged work; a guard also protects the INF sentinel.
static bool bounded_queue(const Graph &g, const std::vector<Vertex> &vertices,
                          size_t reachable_edges, std::vector<Cost> &d,
                          std::vector<Vertex> &cycle) {
    const Work limit = 32*(Work(reachable_edges)+vertices.size()+1);
    const Work check_stride=Work(reachable_edges)+vertices.size()+1;
    Work work=0, next_check=check_stride;
    std::vector<Vertex> pred(g.n,NO_VERTEX), q(vertices.size()+1);
    std::vector<int32_t> pw(g.n,0);
    std::vector<uint8_t> inq(g.n,0);
    size_t head=0,tail=0,cap=q.size();
    auto push_back=[&](Vertex v) { q[tail]=v; if(++tail==cap)tail=0;inq[v]=1; };
    auto push_front=[&](Vertex v) { if(head==0)head=cap; q[--head]=v;inq[v]=1; };
    d.assign(g.n,INF); d[g.source]=0; push_back(g.source);
    while(head!=tail) {
        Vertex u=q[head];if(++head==cap)head=0;inq[u]=0;
        ++work;
        Cost du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j) {
            if(++work>limit) return false;
            const Arc &e=g.arcs[j];
            __int128 candidate=__int128(du)+e.w;
            if(candidate<-INF || candidate>=INF) return false;
            Cost nd=static_cast<Cost>(candidate);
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
static bool bounded_topological(const Graph &g,const std::vector<Vertex> &vertices,
                                size_t reachable_edges,std::vector<Cost> &d,
                                std::vector<Vertex> &cycle) {
    const Work limit=64*(Work(reachable_edges)+vertices.size()+1);
    Work work=0;
    std::vector<uint8_t> state(g.n,0); // idle, active, DFS, finished
    std::vector<size_t> current(g.n);
    std::vector<Vertex> parent(g.n,NO_VERTEX),strict_depth(g.n,0),active,stack,finished;
    std::vector<int32_t> parent_weight(g.n);
    active.reserve(vertices.size());stack.reserve(vertices.size());finished.reserve(vertices.size());
    d.assign(g.n,INF);d[g.source]=0;active.push_back(g.source);state[g.source]=1;
    while(!active.empty()) {
        if(++work>limit)return false;
        finished.clear();
        while(!active.empty()) {
            if(++work>limit)return false;
            Vertex root=active.back();active.pop_back();
            if(state[root]!=1)continue;
            bool violated=false;
            for(size_t j=g.first[root];j<g.first[root+1];++j) {
                if(++work>limit)return false;
                const Arc &e=g.arcs[j];
                if(d[root]!=INF && __int128(d[root])+e.w<d[e.to]) { violated=true;break; }
            }
            if(!violated) { state[root]=0;continue; }
            state[root]=2;current[root]=g.first[root];strict_depth[root]=0;parent[root]=NO_VERTEX;
            stack.push_back(root);
            while(!stack.empty()) {
                if(++work>limit)return false;
                Vertex u=stack.back();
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
                          (strict_depth[u]>strict_depth[e.to] || nd<d[e.to])) {
                    __int128 total=e.w;cycle.clear();Vertex v=u;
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
            Vertex u=finished[k-1];state[u]=0;
            if(d[u]==INF)continue;
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                if(++work>limit)return false;
                const Arc &e=g.arcs[j];__int128 nd=__int128(d[u])+e.w;
                if(nd<-INF || nd>=INF)return false;
                if(nd<d[e.to]) {
                    d[e.to]=Cost(nd);
                    if(state[e.to]==0) { state[e.to]=1;active.push_back(e.to); }
                }
            }
        }
    }
    // A deterministic certificate protects the less usual admissible sweeps.
    if(d[g.source]!=0)return false;
    for(Vertex u:vertices) {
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
        std::vector<Cost> d;
        if(!g.has_negative) { dijkstra(g,d);output.distances(g,d);return 0; }

        // Source reachability also filters irrelevant negative cycles.
        std::vector<uint8_t> seen(g.n,0);
        std::vector<size_t> indegree(g.n,0);
        std::vector<Vertex> reachable;reachable.reserve(g.n);
        reachable.push_back(g.source);seen[g.source]=1;
        size_t reachable_edges=0;bool reachable_negative=false;
        for(size_t at=0;at<reachable.size();++at) {
            Vertex u=reachable[at];
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];++reachable_edges;++indegree[e.to];
                if(e.w<0) {
                    reachable_negative=true;
                    if(e.to==u) { output.cycle(g,{u});return 0; }
                }
                if(!seen[e.to]) { seen[e.to]=1;reachable.push_back(e.to); }
            }
        }
        if(!reachable_negative) { dijkstra(g,d);output.distances(g,d);return 0; }
        std::vector<Vertex> topological;topological.reserve(reachable.size());
        for(Vertex u:reachable) if(!indegree[u])topological.push_back(u);
        for(size_t at=0;at<topological.size();++at) {
            Vertex u=topological[at];
            for(size_t j=g.first[u];j<g.first[u+1];++j)
                if(--indegree[g.arcs[j].to]==0)topological.push_back(g.arcs[j].to);
        }
        if(topological.size()==reachable.size()) {
            d.assign(g.n,INF);d[g.source]=0;
            for(Vertex u:topological) {
                for(size_t j=g.first[u];j<g.first[u+1];++j) {
                    const Arc &e=g.arcs[j];
                    Cost nd=d[u]+e.w;
                    if(nd<d[e.to])d[e.to]=nd;
                }
            }
            output.distances(g,d);return 0;
        }
        std::vector<Vertex> cycle;
#ifndef FORCE_GUARANTEED
#ifndef DISABLE_DAG_POTENTIAL
        std::vector<Cost> dag_phi;
        if(certified_dag_potential(g,reachable,dag_phi,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);
            else { potential_dijkstra(g,dag_phi,d);output.distances(g,d); }
            return 0;
        }
#endif
        if(bounded_topological(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#ifndef FORCE_TOPOLOGICAL
        if(bounded_queue(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
#endif
        // The heuristic did not finish. Discard its labels and use the
        // guaranteed Las Vegas scaling/decomposition algorithm.
        std::vector<Vertex> local(g.n,NO_VERTEX);
        for(size_t i=0;i<reachable.size();++i)local[reachable[i]]=i;
        guaranteed::Graph h;
        h.n=reachable.size();h.edges.reserve(reachable_edges);
        for(Vertex u:reachable) {
            // Comparison keys are vertex IDs: O(log n), independent of m.
            // Only shortest parallel arcs can affect distances or cycles.
            std::map<Vertex,int32_t> minimum;
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];auto [it,inserted]=minimum.emplace(local[e.to],e.w);
                if(!inserted && e.w<it->second)it->second=e.w;
            }
            for(auto [v,w]:minimum)h.edges.push_back({local[u],v,w});
        }
        auto phi=guaranteed::feasible_potential_or_cycle(h,cycle);
        if(!cycle.empty()) {
            for(Vertex &u:cycle)u=reachable[u];
            output.cycle(g,cycle);return 0;
        }
        using Wide = guaranteed::Weight;
        std::vector<Wide> dist(reachable.size());
        MinHeap<Wide> heap(dist);
        std::vector<uint8_t> finite(reachable.size(),0);
        Vertex source=local[g.source];finite[source]=1;dist[source]=0;heap.update(source);
        while(!heap.empty()) {
            Vertex lu=heap.pop();Wide du=dist[lu];
            Vertex u=reachable[lu];
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];Vertex v=local[e.to];
                Wide nd=du+Wide(e.w)+phi[lu]-phi[v];
                if(!finite[v] || nd<dist[v]) { finite[v]=1;dist[v]=nd;heap.update(v); }
            }
        }
        d.assign(g.n,INF);
        for(size_t i=0;i<reachable.size();++i)d[reachable[i]]=(dist[i]-phi[source]+phi[i]).convert_to<Cost>();
        output.distances(g,d);
        return 0;
    } catch(const std::exception &e) { fprintf(stderr,"solver: %s\n",e.what());return 1; }
}

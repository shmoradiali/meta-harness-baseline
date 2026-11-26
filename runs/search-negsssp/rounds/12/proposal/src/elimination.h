#ifndef NEGSSSP_ELIMINATION_H
#define NEGSSSP_ELIMINATION_H
#include "graph_types.h"
#include <algorithm>
#include <cstdint>
#include <deque>
#include <limits>
#include <vector>
#ifndef ELIMINATION_PRODUCT
#define ELIMINATION_PRODUCT 4
#endif
#ifndef ELIMINATION_FACTOR
#define ELIMINATION_FACTOR 64
#endif
#ifndef ELIMINATION_SOLVE_FACTOR
#define ELIMINATION_SOLVE_FACTOR 64
#endif
#ifndef ELIMINATION_LIFT_FACTOR
#define ELIMINATION_LIFT_FACTOR 64
#endif
#ifndef ELIMINATION_FRACTION
#define ELIMINATION_FRACTION 8
#endif
struct EliminationStats {
    const char* result="not-run";
    uint64_t removed=0,kept=0,arcs=0,fill=0,work=0,limit=0,solve_work=0,solve_limit=0,lift_work=0,lift_limit=0;
};
// Exact directed vertex elimination with bounded product and bounded work. The
// protected source is never removed. On every miss public answer/cycle retain
// their original contents, including when answer aliases an input seed vector.
template<class Graph>
bool bounded_elimination(const Graph&g,const std::vector<Vertex>&reached,
                         size_t reached_edges,std::vector<Cost>&answer,
                         std::vector<Vertex>&cycle,EliminationStats*statistics=nullptr) {
    static_assert(ELIMINATION_PRODUCT>=1 && ELIMINATION_PRODUCT<=64);
    static_assert(ELIMINATION_FACTOR>=1 && ELIMINATION_FACTOR<=1024);
    static_assert(ELIMINATION_SOLVE_FACTOR>=1 && ELIMINATION_SOLVE_FACTOR<=1024);
    static_assert(ELIMINATION_LIFT_FACTOR>=1 && ELIMINATION_LIFT_FACTOR<=1024);
    static_assert(ELIMINATION_FRACTION>=1 && ELIMINATION_FRACTION<=1024);
    static_assert(sizeof(size_t)>=8);
    const size_t none=std::numeric_limits<size_t>::max();
    const Cost inf=std::numeric_limits<Cost>::max();
    EliminationStats local;auto*stats=statistics?statistics:&local;*stats={};
    auto fail=[&](const char*reason){stats->result=reason;return false;};
#ifndef ELIMINATION_NO_GATE
    // Algorithm-selection heuristic, not a necessary condition for eventual
    // elimination: many raw-thin vertices, one eligible pivot, and branching.
    std::vector<Vertex>raw_in(g.n,0),raw_out(g.n,0);
    for(Vertex u:reached)for(Vertex j=g.first[u];j<g.first[u+1];++j) {
        if(g.arcs[j].to!=u){++raw_in[g.arcs[j].to];++raw_out[u];}
    }
    size_t thin=0;bool has_pivot=false,branching=false;
    for(Vertex u:reached) {
        uint64_t in=raw_in[u],out=raw_out[u];
        thin+=in+out<=6;
        has_pivot|=u!=g.source && in*out<=ELIMINATION_PRODUCT;
        branching|=in>1 && out>1;
    }
    if(!has_pivot || !branching || thin*2<reached.size())return fail("not-thin");
#endif
    const uint64_t initial=uint64_t(reached.size())+reached_edges+1;
    const uint64_t limit=uint64_t(ELIMINATION_FACTOR)*initial;
    stats->limit=limit;stats->lift_limit=uint64_t(ELIMINATION_LIFT_FACTOR)*initial;
    uint64_t work=0;
    auto charge=[&](){stats->work=++work;return work<=limit;};
    // Immutable provenance is a binary DAG, not an eagerly expanded walk.
    // Leaf left==none stores an exact original CSR arc and its original tail.
    struct Provenance {size_t left,right;Vertex tail,arc;};
    struct Edge {Vertex from,to;Cost w;size_t provenance;};
    std::vector<Provenance>provenance;
    std::vector<Edge>edges;
    // Flat pair table: every probe is explicitly charged, hence even an
    // adversarial collision set can only cause a clean bounded miss.
    struct Pair {Vertex from,to;size_t edge,prev_in,next_in,prev_out,next_out;};
    std::vector<Pair>pairs;
    std::vector<size_t>head_in(g.n,none),head_out(g.n,none),degree_in(g.n,0),degree_out(g.n,0);
    size_t table_size=64;
    while(table_size<2*(reached_edges+size_t(ELIMINATION_PRODUCT)*reached.size()+1))table_size*=2;
    std::vector<size_t>table(table_size,none);
    auto slot_for=[&](Vertex u,Vertex v,size_t&slot){
        uint64_t key=(uint64_t(u)<<32)|v;
        key^=key>>30;key*=UINT64_C(0xbf58476d1ce4e5b9);key^=key>>27;
        key*=UINT64_C(0x94d049bb133111eb);key^=key>>31;
        slot=size_t(key)&(table_size-1);
        while(true){
            if(!charge())return false;
            size_t id=table[slot];if(id==none || (pairs[id].from==u && pairs[id].to==v))return true;
            slot=(slot+1)&(table_size-1);
        }
    };
    auto set_edge=[&](size_t slot,Vertex u,Vertex v,size_t edge){
        if(table[slot]!=none){pairs[table[slot]].edge=edge;return;}
        size_t id=pairs.size();pairs.push_back({u,v,edge,none,head_in[v],none,head_out[u]});
        if(head_in[v]!=none)pairs[head_in[v]].prev_in=id;
        if(head_out[u]!=none)pairs[head_out[u]].prev_out=id;
        head_in[v]=id;head_out[u]=id;++degree_in[v];++degree_out[u];table[slot]=id;
    };
    auto erase_pair=[&](size_t id){
        const auto&p=pairs[id];
        if(p.prev_in==none)head_in[p.to]=p.next_in;else pairs[p.prev_in].next_in=p.next_in;
        if(p.next_in!=none)pairs[p.next_in].prev_in=p.prev_in;
        if(p.prev_out==none)head_out[p.from]=p.next_out;else pairs[p.prev_out].next_out=p.next_out;
        if(p.next_out!=none)pairs[p.next_out].prev_out=p.prev_out;
        --degree_in[p.to];--degree_out[p.from];
    };
    std::vector<uint8_t>active(g.n,0),queued(g.n,0);
    for(Vertex u:reached)active[u]=1;
    // Expand only under an explicit original-size budget, erasing nonnegative
    // closed subwalks online. A negative closed walk must expose a simple
    // negative cycle before all of its arcs have been consumed.
    auto lift=[&](const std::vector<size_t>&roots){
        uint64_t used=0;
        auto spend=[&](){stats->lift_work=++used;return used<=stats->lift_limit;};
        if(roots.empty())return false;
        std::vector<size_t>tasks;tasks.reserve(roots.size());
        for(size_t i=roots.size();i>0;--i){if(!spend())return false;tasks.push_back(roots[i-1]);}
        std::vector<Vertex>position(g.n,NO_VERTEX),vertices;
        std::vector<__int128>prefix;
        Vertex current=NO_VERTEX,start=NO_VERTEX;
        __int128 total=0;
        while(!tasks.empty()) {
            if(!spend())return false;
            size_t p=tasks.back();tasks.pop_back();
            if(p>=provenance.size())return false;
            const auto&node=provenance[p];
            if(node.left!=none) {
                if(!spend())return false;
                tasks.push_back(node.right);tasks.push_back(node.left);continue;
            }
            Vertex u=node.tail;const auto&e=g.arcs[node.arc];
            if(current==NO_VERTEX){current=u;start=u;vertices.push_back(u);prefix.push_back(0);position[u]=0;}
            if(current!=u)return false;
            total+=e.w;
            Vertex v=e.to;
            if(position[v]!=NO_VERTEX) {
                size_t at=position[v];__int128 weight=total-prefix[at];
                if(weight<0) {
                    std::vector<Vertex>candidate(vertices.begin()+at,vertices.end());
                    if(candidate.empty())return false;
                    cycle.swap(candidate);return true;
                }
                // Remove only a proved nonnegative cycle. prefix[at] remains
                // the total along the surviving simple path, not the old walk.
                for(size_t i=vertices.size();i>at+1;--i) {
                    if(!spend())return false;
                    position[vertices[i-1]]=NO_VERTEX;
                }
                vertices.resize(at+1);prefix.resize(at+1);total=prefix.back();
            }else {
                if(!spend())return false;
                position[v]=Vertex(vertices.size());vertices.push_back(v);prefix.push_back(total);
            }
            current=v;
        }
        (void)start;return false;
    };
    // Every map entry names one immutable edge, minimizing each ordered pair.
    for(Vertex u:reached)for(Vertex j=g.first[u];j<g.first[u+1];++j) {
        if(!charge())return fail("budget-build");
        const auto&e=g.arcs[j];
        if(e.to==u) {
            if(e.w<0) {
                provenance.push_back({none,none,u,j});
                if(lift({provenance.size()-1})){stats->result="cycle";return true;}
                return fail("lifting");
            }
            continue;
        }
        size_t slot;if(!slot_for(u,e.to,slot))return fail("budget-build");
        if(table[slot]!=none && edges[pairs[table[slot]].edge].w<=e.w)continue;
        provenance.push_back({none,none,u,j});
        size_t id=edges.size();edges.push_back({u,e.to,Cost(e.w),provenance.size()-1});
        set_edge(slot,u,e.to,id);
    }
    auto small=[&](Vertex u){return u!=g.source && active[u] &&
        (degree_in[u]==0 || degree_out[u]==0 ||
         (degree_in[u]<=ELIMINATION_PRODUCT && degree_out[u]<=ELIMINATION_PRODUCT &&
          degree_in[u]*degree_out[u]<=ELIMINATION_PRODUCT));};
    std::deque<Vertex>candidates;
    auto enqueue=[&](Vertex u){if(!queued[u] && small(u)){queued[u]=1;candidates.push_back(u);}};
    for(Vertex u:reached)enqueue(u);
    struct Removal {Vertex vertex;size_t begin,end;};
    std::vector<Removal>removed;
    std::vector<size_t>recorded_incoming,ins,outs,incident;
    while(!candidates.empty()) {
        if(!charge())return fail("budget-eliminate");
        Vertex pivot=candidates.front();candidates.pop_front();queued[pivot]=0;
        if(!small(pivot))continue;
        ins.clear();outs.clear();incident.clear();
        ins.reserve(degree_in[pivot]);outs.reserve(degree_out[pivot]);
        for(size_t id=head_in[pivot];id!=none;id=pairs[id].next_in){
            if(!charge())return fail("budget-eliminate");
            ins.push_back(pairs[id].edge);incident.push_back(id);
        }
        for(size_t id=head_out[pivot];id!=none;id=pairs[id].next_out){
            if(!charge())return fail("budget-eliminate");
            outs.push_back(pairs[id].edge);incident.push_back(id);
        }
        for(size_t id:incident){if(!charge())return fail("budget-eliminate");erase_pair(id);}
        active[pivot]=0;
        // Incoming records, read in reverse order, recover source distances.
        size_t begin=recorded_incoming.size();
        recorded_incoming.insert(recorded_incoming.end(),ins.begin(),ins.end());
        removed.push_back({pivot,begin,recorded_incoming.size()});stats->removed=removed.size();
        for(size_t left:ins)for(size_t right:outs) {
            if(!charge())return fail("budget-eliminate");
            Vertex u=edges[left].from,v=edges[right].to;
            __int128 sum=__int128(edges[left].w)+edges[right].w;
            if(sum<std::numeric_limits<Cost>::min() || sum>=inf)return fail("fill-range");
            if(u==v && sum>=0)continue;
            size_t slot=0;
            if(u!=v && !slot_for(u,v,slot))return fail("budget-eliminate");
            if(u!=v && table[slot]!=none && edges[pairs[table[slot]].edge].w<=sum)continue;
            size_t p=provenance.size();
            provenance.push_back({edges[left].provenance,edges[right].provenance,0,0});
            if(u==v) {
                if(lift({p})){stats->result="cycle";return true;}
                return fail("lifting");
            }
            size_t id=edges.size();edges.push_back({u,v,Cost(sum),p});++stats->fill;
            set_edge(slot,u,v,id);
        }
        for(size_t id:ins)enqueue(edges[id].from);
        for(size_t id:outs)enqueue(edges[id].to);
    }
    if(removed.empty() || uint64_t(removed.size())*ELIMINATION_FRACTION<reached.size())return fail("small-reduction");
    std::vector<Vertex>kept;kept.reserve(reached.size()-removed.size());
    size_t kept_edges=0;
    for(Vertex u:reached)if(active[u]){kept.push_back(u);kept_edges+=degree_out[u];}
    stats->kept=kept.size();stats->arcs=kept_edges;
    const uint64_t stride=uint64_t(kept.size())+kept_edges+1;
    stats->solve_limit=uint64_t(ELIMINATION_SOLVE_FACTOR)*stride;
    uint64_t solved=0,next_check=stride;
    auto solve_charge=[&](){stats->solve_work=++solved;return solved<=stats->solve_limit;};
    auto add=[&](Cost a,Cost b,Cost&sum){return !__builtin_add_overflow(a,b,&sum)&&sum!=inf;};
    std::vector<Cost>d(g.n,inf);
    std::vector<size_t>pred(g.n,none);
    std::vector<uint8_t>state(g.n,0),color(g.n,0);
    std::vector<Vertex>queue(kept.size()+1),path;
    size_t head=0,tail=0,capacity=queue.size();
    auto back=[&](Vertex u){queue[tail]=u;if(++tail==capacity)tail=0;state[u]=1;};
    auto front=[&](Vertex u){if(head==0)head=capacity;queue[--head]=u;state[u]=1;};
    auto check_cycle=[&](){
        for(Vertex u:kept){if(!solve_charge())return -1;color[u]=0;}
        for(Vertex root:kept) {
            if(!solve_charge())return -1;
            if(color[root])continue;
            Vertex v=root;path.clear();
            while(v!=NO_VERTEX && color[v]==0) {
                if(!solve_charge())return -1;
                color[v]=1;path.push_back(v);v=pred[v]==none?NO_VERTEX:edges[pred[v]].from;
            }
            if(v!=NO_VERTEX && color[v]==1) {
                Vertex start=v;__int128 sum=0;std::vector<size_t>roots;
                do {if(!solve_charge())return -1;size_t id=pred[v];roots.push_back(edges[id].provenance);sum+=edges[id].w;v=edges[id].from;}while(v!=start);
                if(sum<0) {std::reverse(roots.begin(),roots.end());return lift(roots)?1:-2;}
            }
            for(Vertex u:path){if(!solve_charge())return -1;color[u]=2;}
        }
        return 0;
    };
    d[g.source]=0;back(g.source);
    while(head!=tail) {
        if(!solve_charge())return fail("budget-solve");
        Vertex u=queue[head];if(++head==capacity)head=0;state[u]=2;Cost du=d[u];
        for(size_t pair=head_out[u];pair!=none;pair=pairs[pair].next_out) {
            if(!solve_charge())return fail("budget-solve");
            size_t id=pairs[pair].edge;const auto&e=edges[id];Cost candidate;
            if(!add(du,e.w,candidate))return fail("walk-range");
            if(candidate<d[e.to]) {
                d[e.to]=candidate;pred[e.to]=id;
                if(state[e.to]!=1){if(state[e.to]==2)front(e.to);else back(e.to);}
            }
        }
        if(solved>=next_check) {
            int result=check_cycle();
            if(result<0)return fail(result==-1?"budget-solve":"lifting");
            if(result>0){stats->result="cycle";return true;}
            next_check=solved+stride;
        }
    }
    for(size_t r=removed.size();r>0;--r) {
        const auto&record=removed[r-1];Cost best=inf;
        for(size_t at=record.begin;at<record.end;++at) {
            const auto&e=edges[recorded_incoming[at]];if(d[e.from]==inf)continue;Cost candidate;
            if(!add(d[e.from],e.w,candidate))return fail("answer-range");
            best=std::min(best,candidate);
        }
        d[record.vertex]=best;
    }
    if(d[g.source]!=0)return fail("source-not-zero");
    for(Vertex u:reached) {
        if(d[u]==inf)return fail("not-finite");
        for(Vertex j=g.first[u];j<g.first[u+1];++j) {
            const auto&e=g.arcs[j];if(__int128(d[u])+e.w<d[e.to])return fail("infeasible");
        }
    }
    answer.swap(d);stats->result="distances";return true;
}
#endif

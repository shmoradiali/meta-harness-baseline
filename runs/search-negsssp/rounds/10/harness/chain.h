#ifndef NEGSSSP_CHAIN_H
#define NEGSSSP_CHAIN_H
#include "graph_types.h"
#include <algorithm>
#include <cstdio>
#include <limits>
#include <vector>

// Exact maximal 1-in/1-out path elimination. The compressed kernel is optional:
// it has a fixed linear work cap and never invokes the guaranteed solver itself.
// Original Graph/Arc32 storage and the original R8 portfolio remain unchanged.
#ifndef CHAIN_FACTOR
#define CHAIN_FACTOR 64
#endif
#ifndef CHAIN_MODE
#define CHAIN_MODE 1 // 0 FIFO, 1 Pape, 2 small-label-first
#endif
#ifndef CHAIN_FRACTION
#define CHAIN_FRACTION 8 // attempt only if at least 1/Fraction of reached nodes vanish
#endif

struct ChainStats {
    size_t reached=0,edges=0,removed=0,vertices=0,arcs=0;
    uint64_t work=0,limit=0;
    const char* result="unstarted";
    void print()const {
        std::fprintf(stderr,"chain reached=%zu edges=%zu removed=%zu reduced=%zu/%zu work=%llu/%llu result=%s\n",
                     reached,edges,removed,vertices,arcs,
                     (unsigned long long)work,(unsigned long long)limit,result);
    }
};

template<class Graph>
bool bounded_chain(const Graph& g,const std::vector<Vertex>& reached,
                   size_t reached_edges,std::vector<Cost>& answer,
                   std::vector<Vertex>& cycle,ChainStats* stats=nullptr) {
    static_assert(CHAIN_FACTOR>=1 && CHAIN_FACTOR<=1024);
    static_assert(CHAIN_MODE>=0 && CHAIN_MODE<=2);
    static_assert(CHAIN_FRACTION>=1 && CHAIN_FRACTION<=1024);
    ChainStats local;if(!stats)stats=&local;
    *stats=ChainStats{};stats->reached=reached.size();stats->edges=reached_edges;
    cycle.clear();
    auto fail=[&](const char*why){stats->result=why;return false;};
    // A cheap necessary condition avoids degree-arc scans on branching graphs.
    size_t possible=0;
    for(Vertex u:reached)if(u!=g.source && g.first[u+1]-g.first[u]==1)++possible;
    if(possible*CHAIN_FRACTION<reached.size())return fail("few-outdegree-one");
    std::vector<Vertex> indegree(g.n,0),map(g.n,NO_VERTEX),original;
    for(const auto&e:g.arcs)++indegree[e.to];
    original.reserve(reached.size());
    for(Vertex u:reached) {
        if(u==g.source || indegree[u]!=1 || g.first[u+1]-g.first[u]!=1) {
            map[u]=static_cast<Vertex>(original.size());original.push_back(u);
        }else ++stats->removed;
    }
    if(stats->removed*CHAIN_FRACTION<reached.size())return fail("few-one-one");
    if(stats->removed==0)return fail("no-chain");
    const Vertex n=static_cast<Vertex>(original.size());
    const Vertex source=map[g.source];
    struct Edge{Vertex to,first_arc;Cost weight;};
    std::vector<Vertex> first(size_t(n)+1,0);
    std::vector<Edge> arcs;arcs.reserve(reached_edges-stats->removed);
    for(Vertex at=0;at<n;++at) {
        Vertex u=original[at];
        for(Vertex j=g.first[u];j<g.first[u+1];++j) {
            Vertex v=g.arcs[j].to;Cost weight=g.arcs[j].w;
            while(map[v]==NO_VERTEX) {
                // Reached suppressed nodes have one original in/out arc. Each
                // belongs to exactly one chain, so all such walks total O(n).
                const auto&e=g.arcs[g.first[v]];
                weight+=Cost(e.w);v=e.to;
            }
            arcs.push_back({map[v],j,weight});
        }
        first[at+1]=static_cast<Vertex>(arcs.size());
    }
    stats->vertices=n;stats->arcs=arcs.size();
    const Cost inf=std::numeric_limits<Cost>::max();
    std::vector<Cost>d(n,inf);
    std::vector<Vertex>pred(n,NO_VERTEX),pred_arc(n,NO_VERTEX),queue(size_t(n)+1),path;
    std::vector<uint8_t>state(n,0),color(n,0);
    const uint64_t stride=uint64_t(n)+arcs.size()+1;
    const uint64_t limit=uint64_t(CHAIN_FACTOR)*stride;
    uint64_t work=0,next_check=stride;
    stats->limit=limit;
    auto charge=[&](){stats->work=++work;return work<=limit;};
    auto add=[&](Cost a,Cost b,Cost&sum){
        return !__builtin_add_overflow(a,b,&sum) && sum!=inf;
    };
    // Expand a verified negative compressed cycle only once. A simple reduced
    // cycle expands to distinct original vertices: suppressed chain interiors
    // are pairwise disjoint and contain no retained vertex.
    auto expand_cycle=[&](const std::vector<Vertex>& reduced){
        std::vector<Vertex>candidate;
        __int128 total=0;
        for(size_t at=0;at<reduced.size();++at) {
            Vertex u=reduced[at],v=reduced[(at+1)%reduced.size()];
            if(pred[v]!=u)return false;
            const auto&e=arcs[pred_arc[v]];
            Vertex current=original[u],j=e.first_arc;
            candidate.push_back(current);
            for(;;) {
                const auto&old=g.arcs[j];total+=old.w;current=old.to;
                if(current==original[v])break;
                if(map[current]!=NO_VERTEX)return false;
                candidate.push_back(current);j=g.first[current];
            }
        }
        if(total>=0)return false;
        cycle.swap(candidate);return true;
    };
    auto check_cycle=[&](){
        // Pay reset, roots, path visits and extraction separately, not merely
        // the number of successful relaxations.
        for(Vertex u=0;u<n;++u){if(!charge())return -1;color[u]=0;}
        for(Vertex root=0;root<n;++root) {
            if(!charge())return -1;
            if(color[root])continue;
            Vertex v=root;path.clear();
            while(v!=NO_VERTEX && color[v]==0) {
                if(!charge())return -1;
                color[v]=1;path.push_back(v);v=pred[v];
            }
            if(v!=NO_VERTEX && color[v]==1) {
                const Vertex start=v;__int128 total=0;
                std::vector<Vertex>candidate;
                do {
                    if(!charge())return -1;
                    candidate.push_back(v);total+=arcs[pred_arc[v]].weight;v=pred[v];
                }while(v!=start);
                if(total<0) {
                    std::reverse(candidate.begin(),candidate.end());
                    return expand_cycle(candidate)?1:-2;
                }
            }
            for(Vertex u:path){if(!charge())return -1;color[u]=2;}
        }
        return 0;
    };
    size_t head=0,tail=0;const size_t capacity=queue.size();
    auto back=[&](Vertex u){queue[tail]=u;if(++tail==capacity)tail=0;state[u]=1;};
    auto front=[&](Vertex u){if(head==0)head=capacity;queue[--head]=u;state[u]=1;};
    d[source]=0;back(source);
    while(head!=tail) {
        if(!charge())return fail("budget");
        Vertex u=queue[head];if(++head==capacity)head=0;state[u]=2;
        const Cost du=d[u];
        for(Vertex j=first[u];j<first[u+1];++j) {
            if(!charge())return fail("budget");
            const auto&e=arcs[j];Cost candidate;
            if(!add(du,e.weight,candidate))return fail("numeric");
            if(candidate<d[e.to]) {
                d[e.to]=candidate;pred[e.to]=u;pred_arc[e.to]=j;
                if(state[e.to]!=1) {
                    if constexpr(CHAIN_MODE==1) {
                        if(state[e.to]==2)front(e.to);else back(e.to);
                    }else if constexpr(CHAIN_MODE==2) {
                        if(head!=tail && candidate<d[queue[head]])front(e.to);else back(e.to);
                    }else back(e.to);
                }
            }
        }
        if(work>=next_check) {
            int result=check_cycle();
            if(result<0)return fail(result==-1?"budget":"expansion");
            if(result>0){stats->result="cycle";return true;}
            next_check=work+stride;
        }
    }
    answer.assign(g.n,inf);
    for(Vertex u=0;u<n;++u) {
        if(d[u]==inf)return fail("not-finite");
        answer[original[u]]=d[u];
    }
    // Recover each eliminated vertex along its unique original incoming path.
    // Only retained endpoints can be shared; each interior is written once.
    for(Vertex u=0;u<n;++u) {
        Vertex old=original[u];
        for(Vertex j=g.first[old];j<g.first[old+1];++j) {
            Vertex v=g.arcs[j].to;Cost value;
            if(!add(d[u],Cost(g.arcs[j].w),value))return fail("numeric");
            while(map[v]==NO_VERTEX) {
                answer[v]=value;
                const auto&e=g.arcs[g.first[v]];
                if(!add(value,Cost(e.w),value))return fail("numeric");
                v=e.to;
            }
        }
    }
    if(answer[g.source]!=0)return fail("source-not-zero");
    for(Vertex u:reached) {
        if(answer[u]==inf)return fail("not-finite");
        for(Vertex j=g.first[u];j<g.first[u+1];++j) {
            const auto&e=g.arcs[j];
            if(__int128(answer[u])+e.w<answer[e.to])return fail("infeasible");
        }
    }
    stats->result="distances";return true;
}
#endif

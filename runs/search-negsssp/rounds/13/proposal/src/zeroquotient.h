#ifndef NEGSSSP_ZERO_QUOTIENT_H
#define NEGSSSP_ZERO_QUOTIENT_H
#include "graph_types.h"
#include "zero_partition.h"
#include <algorithm>
#include <cstdint>
#include <limits>
#include <vector>
#ifndef ZERO_QUOTIENT_FACTOR
#define ZERO_QUOTIENT_FACTOR 64
#endif
#ifndef ZERO_QUOTIENT_FRACTION
#define ZERO_QUOTIENT_FRACTION 8
#endif
struct ZeroQuotientStats {
    const char* result="not-run";
    uint64_t vertices=0,arcs=0,removed=0,work=0,limit=0;
};
// Exact contraction, rather than a feedback potential: zero-reduced SCCs are
// genuinely replaced by vertices. h is a finite fixed source-tree reweighting.
// All failures leave answer and cycle unchanged. Only the correction loop is
// iterative; it is bounded by a fixed multiple of quotient size.
template<class Graph>
bool bounded_zero_quotient(const Graph&g,const std::vector<Vertex>&reached,
                          size_t reached_edges,const std::vector<Cost>&h,
                          std::vector<Cost>&answer,std::vector<Vertex>&cycle,
                          ZeroQuotientStats*statistics=nullptr,
                          const ZeroQuotientPartition*partition=nullptr) {
    static_assert(ZERO_QUOTIENT_FACTOR>=1 && ZERO_QUOTIENT_FACTOR<=1024);
    static_assert(ZERO_QUOTIENT_FRACTION>=1 && ZERO_QUOTIENT_FRACTION<=1024);
    ZeroQuotientStats local;
    auto*stats=statistics?statistics:&local;*stats={};
    auto fail=[&](const char*reason){stats->result=reason;return false;};
    const Cost inf=std::numeric_limits<Cost>::max();
    if(h.size()!=g.n || h[g.source]==inf)return fail("invalid-seed");
    for(Vertex u:reached)if(h[u]==inf)return fail("invalid-seed");
    auto zero=[&](Vertex u,const auto&e){return __int128(e.w)+h[u]-h[e.to]==0;};
    // An optional partition is obtained by the same source DFS that fixed h.
    // Without it the standalone API retains its independent exact Tarjan pass.
    ZeroQuotientPartition owned;
    if(!partition) {
    // Iterative Tarjan restricted to exact zero-reduced original arcs.
    constexpr Vertex active=Vertex(1)<<31;
    auto& component=owned.component;component.assign(g.n,NO_VERTEX);
    std::vector<Vertex>low(g.n),cursor(g.n),dfs,pending;
    auto& first=owned.first;first.assign(1,0);auto& members=owned.members;
    dfs.reserve(reached.size());pending.reserve(reached.size());members.reserve(reached.size());
    Vertex count=0;auto& components=owned.components;
    auto discover=[&](Vertex u){
        low[u]=count;component[u]=(count++)|active;cursor[u]=g.first[u];
        dfs.push_back(u);pending.push_back(u);
    };
    for(Vertex root:reached) {
        if(component[root]!=NO_VERTEX)continue;
        discover(root);
        while(!dfs.empty()) {
            Vertex u=dfs.back();
            if(cursor[u]!=g.first[u+1]) {
                const auto&e=g.arcs[cursor[u]++];if(!zero(u,e))continue;
                Vertex v=e.to;
                if(component[v]==NO_VERTEX)discover(v);
                else if(component[v]&active)low[u]=std::min(low[u],component[v]&~active);
            }else {
                dfs.pop_back();
                if(low[u]==(component[u]&~active)) {
                    Vertex v;
                    do {v=pending.back();pending.pop_back();component[v]=components;members.push_back(v);}while(v!=u);
                    ++components;first.push_back(Vertex(members.size()));
                }
                if(!dfs.empty())low[dfs.back()]=std::min(low[dfs.back()],low[u]);
            }
        }
    }
        partition=&owned;
    }
    const Vertex components=partition->components;
    const auto&component=partition->component;
    const auto&first=partition->first;
    const auto&members=partition->members;
    if(components==0 || components>reached.size() || component.size()!=g.n)
        return fail("invalid-partition");
    stats->vertices=components;stats->removed=reached.size()-components;
    if(stats->removed==0 || stats->removed*ZERO_QUOTIENT_FRACTION<reached.size())return fail("small-quotient");
    if(first.size()!=size_t(components)+1 || members.size()!=reached.size())
        return fail("invalid-partition");
    struct Edge {Vertex to,tail,original_arc;Cost weight;};
    std::vector<Vertex>qfirst(size_t(components)+1,0);
    std::vector<Edge>arcs;arcs.reserve(std::min(reached_edges,size_t(components)*4));
    for(Vertex c=0;c<components;++c) {
        for(Vertex at=first[c];at<first[c+1];++at) {
            Vertex u=members[at];
            for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                const auto&e=g.arcs[j];
                __int128 reduced=__int128(e.w)+h[u]-h[e.to];
                if(component[e.to]==c && reduced>=0)continue;
                if(reduced<std::numeric_limits<Cost>::min() || reduced>=inf)return fail("reweight-range");
                arcs.push_back({component[e.to],u,j,Cost(reduced)});
            }
        }
        qfirst[c+1]=Vertex(arcs.size());
    }
    stats->arcs=arcs.size();
    const uint64_t stride=uint64_t(components)+arcs.size()+1;
    const uint64_t limit=uint64_t(ZERO_QUOTIENT_FACTOR)*stride;
    uint64_t work=0,next_check=stride;stats->limit=limit;
    auto charge=[&](){stats->work=++work;return work<=limit;};
    std::vector<Cost>d(components,inf);
    std::vector<Vertex>pred(components,NO_VERTEX),pred_arc(components,NO_VERTEX),queue(size_t(components)+1),path;
    std::vector<uint8_t>state(components,0),color(components,0);
    auto add=[&](Cost a,Cost b,Cost&sum){return !__builtin_add_overflow(a,b,&sum) && sum!=inf;};
    // A simple quotient cycle visits each component once. Therefore one simple
    // zero path within each used SCC gives a simple original cycle. These BFSs
    // scan disjoint components; all lifting work is O(m+n), once on success.
    auto lift=[&](const std::vector<Vertex>& reduced_cycle){
        std::vector<Vertex>parent(g.n,NO_VERTEX),parent_arc(g.n,NO_VERTEX),bfs,reverse_path,candidate;
        __int128 total=0;
        for(size_t at=0;at<reduced_cycle.size();++at) {
            Vertex c=reduced_cycle[at],next=reduced_cycle[(at+1)%reduced_cycle.size()];
            if(pred[next]!=c)return false;
            const Edge&incoming=arcs[pred_arc[c]];
            const Edge&outgoing=arcs[pred_arc[next]];
            Vertex entry=g.arcs[incoming.original_arc].to,exit=outgoing.tail;
            if(component[entry]!=c || component[exit]!=c)return false;
            bfs.clear();bfs.push_back(entry);parent[entry]=entry;
            for(size_t k=0;k<bfs.size() && parent[exit]==NO_VERTEX;++k) {
                Vertex u=bfs[k];
                for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                    const auto&e=g.arcs[j];
                    if(component[e.to]!=c || parent[e.to]!=NO_VERTEX || !zero(u,e))continue;
                    parent[e.to]=u;parent_arc[e.to]=j;bfs.push_back(e.to);
                    if(e.to==exit)break;
                }
            }
            if(parent[exit]==NO_VERTEX)return false;
            reverse_path.clear();Vertex v=exit;
            while(v!=entry) {reverse_path.push_back(v);total+=g.arcs[parent_arc[v]].w;v=parent[v];}
            candidate.push_back(entry);
            for(size_t k=reverse_path.size();k>0;--k)candidate.push_back(reverse_path[k-1]);
            total+=g.arcs[outgoing.original_arc].w;
        }
        if(total>=0)return false;
        cycle.swap(candidate);return true;
    };
    auto check_cycle=[&](){
        for(Vertex u=0;u<components;++u){if(!charge())return -1;color[u]=0;}
        for(Vertex root=0;root<components;++root) {
            if(!charge())return -1;
            if(color[root])continue;
            Vertex v=root;path.clear();
            while(v!=NO_VERTEX && color[v]==0) {
                if(!charge())return -1;
                color[v]=1;path.push_back(v);v=pred[v];
            }
            if(v!=NO_VERTEX && color[v]==1) {
                Vertex start=v;__int128 total=0;std::vector<Vertex>candidate;
                do {if(!charge())return -1;candidate.push_back(v);total+=arcs[pred_arc[v]].weight;v=pred[v];}while(v!=start);
                if(total<0) {
                    std::reverse(candidate.begin(),candidate.end());
                    return lift(candidate)?1:-2;
                }
            }
            for(Vertex u:path){if(!charge())return -1;color[u]=2;}
        }
        return 0;
    };
    size_t head=0,tail=0,capacity=queue.size();
    auto back=[&](Vertex u){queue[tail]=u;if(++tail==capacity)tail=0;state[u]=1;};
    auto front=[&](Vertex u){if(head==0)head=capacity;queue[--head]=u;state[u]=1;};
    d[component[g.source]]=0;back(component[g.source]);
    while(head!=tail) {
        if(!charge())return fail("budget");
        Vertex u=queue[head];if(++head==capacity)head=0;state[u]=2;Cost du=d[u];
        for(Vertex j=qfirst[u];j<qfirst[u+1];++j) {
            if(!charge())return fail("budget");
            const auto&e=arcs[j];Cost candidate;
            if(!add(du,e.weight,candidate))return fail("walk-range");
            if(candidate<d[e.to]) {
                d[e.to]=candidate;pred[e.to]=u;pred_arc[e.to]=j;
                if(state[e.to]!=1){if(state[e.to]==2)front(e.to);else back(e.to);}
            }
        }
        if(work>=next_check) {
            int result=check_cycle();
            if(result<0)return fail(result==-1?"budget":"lifting");
            if(result>0){stats->result="cycle";return true;}
            next_check=work+stride;
        }
    }
    std::vector<Cost>candidate(g.n,inf);
    for(Vertex u:reached) {
        if(d[component[u]]==inf)return fail("not-finite");
        __int128 value=__int128(d[component[u]])+h[u]-h[g.source];
        if(value<std::numeric_limits<Cost>::min() || value>=inf)return fail("answer-range");
        candidate[u]=Cost(value);
    }
    if(candidate[g.source]!=0)return fail("source-not-zero");
    for(Vertex u:reached)for(Vertex j=g.first[u];j<g.first[u+1];++j) {
        const auto&e=g.arcs[j];if(__int128(candidate[u])+e.w<candidate[e.to])return fail("infeasible");
    }
    answer.swap(candidate);stats->result="distances";return true;
}
#endif

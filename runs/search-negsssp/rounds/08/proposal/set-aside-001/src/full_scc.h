#ifndef NEGSSSP_FULL_SCC_H
#define NEGSSSP_FULL_SCC_H
#include "graph_types.h"
#include "radix_heap.h"
#include <algorithm>
#include <cstdint>
#include <limits>
#include <vector>

// Source reachability, simple source-tree seeds, and full SCCs are obtained
// in ONE DFS. Native counts are safe because n,m<=INT32_MAX.
struct FullSCCData {
    Vertex components=0,negative_selfloop=NO_VERTEX;
    size_t reachable_edges=0;
    bool reachable_negative=false;
    std::vector<Vertex> reachable,component,first,members;
};
template<class Graph>
FullSCCData decompose_full_scc(const Graph& g,std::vector<Cost>& seeds) {
    const Vertex n=g.n;FullSCCData data;
    data.component.assign(n,NO_VERTEX);data.reachable.reserve(n);
    std::vector<Vertex> number(n,NO_VERTEX),low(n),cursor(n),dfs,tarjan;
    std::vector<uint8_t> onstack(n,0);
    dfs.reserve(n);tarjan.reserve(n);
    seeds.assign(n,std::numeric_limits<Cost>::max());seeds[g.source]=0;
    Vertex count=0;
    auto discover=[&](Vertex u){
        number[u]=low[u]=count++;cursor[u]=g.first[u];onstack[u]=1;
        dfs.push_back(u);tarjan.push_back(u);data.reachable.push_back(u);
    };
    discover(g.source);
    while(!dfs.empty()) {
        Vertex u=dfs.back();
        if(cursor[u]!=g.first[u+1]) {
            const auto& e=g.arcs[cursor[u]++];++data.reachable_edges;
            if(e.w<0) {
                data.reachable_negative=true;
                if(e.to==u){data.negative_selfloop=u;return data;}
            }
            Vertex v=e.to;
            if(number[v]==NO_VERTEX){seeds[v]=seeds[u]+e.w;discover(v);}
            else if(onstack[v])low[u]=std::min(low[u],number[v]);
            continue;
        }
        dfs.pop_back();
        if(!dfs.empty())low[dfs.back()]=std::min(low[dfs.back()],low[u]);
        if(low[u]==number[u]) {
            Vertex v;
            do{v=tarjan.back();tarjan.pop_back();onstack[v]=0;data.component[v]=data.components;}while(v!=u);
            ++data.components;
        }
    }
    data.first.assign(size_t(data.components)+1,0);
    for(Vertex u:data.reachable)++data.first[data.component[u]+1];
    for(Vertex c=0;c<data.components;++c)data.first[c+1]+=data.first[c];
    auto next=data.first;data.members.resize(data.reachable.size());
    for(Vertex u:data.reachable)data.members[next[data.component[u]]++]=u;
    return data;
}

// Full-graph SCC decomposition, not SCCs of reduced/nonpositive edges.
// Process SCCs in condensation order. An all-source, bounded FIFO correction
// computes a local feasible potential. Multi-entry Dijkstra propagates exact
// incoming labels inside that SCC; crossing arcs are scanned only once.
// Failed local correction discards the entire optional attempt.
template<bool SourceDistances=false,class Graph>
bool certified_full_scc(const Graph& g,const FullSCCData& data,
                        std::vector<Cost>& phi,std::vector<Vertex>& cycle) {
    cycle.clear();
    const Cost maximum=std::numeric_limits<Cost>::max();
    const Vertex n=g.n,components=data.components;
    const auto& reachable=data.reachable;
    const auto& component=data.component;
    const auto& first=data.first;
    const auto& members=data.members;
#ifdef SCC_STATS
    Vertex largest=0;for(Vertex c=0;c<components;++c)largest=std::max(largest,first[c+1]-first[c]);
    fprintf(stderr,"FULL_SCC parts=%u largest=%u vertices=%zu\n",components,largest,reachable.size());
#endif
    // A single SCC has no decomposition benefit: use the accepted portfolio.
    if(components==1)return false;
    std::vector<Cost> q(n,0);
    phi.assign(n,SourceDistances?maximum:0);if constexpr(SourceDistances)phi[g.source]=0;
    std::vector<Vertex> pred(n,NO_VERTEX),fifo(reachable.size()+1),path;
    std::vector<int32_t> pw(n,0);
    std::vector<uint8_t> inq(n,0),color(n,0);
    auto checked_add=[&](Cost a,int32_t w,Cost& b){
        return !__builtin_add_overflow(a,Cost(w),&b) && b>-maximum && b<maximum;
    };
    for(Vertex backwards=components;backwards>0;--backwards) {
        const Vertex c=backwards-1;
        const size_t begin=first[c],end=first[c+1],vertices=end-begin;
        uint64_t arcs=0;bool negative=false;
        for(size_t at=begin;at<end;++at) {
            Vertex u=members[at];arcs+=g.first[u+1]-g.first[u];
            for(Vertex j=g.first[u];j<g.first[u+1];++j)
                if(component[g.arcs[j].to]==c && g.arcs[j].w<0)negative=true;
        }
        if(negative) {
            // Caps count scans, queue removals, and every predecessor visit.
            const uint64_t stride=arcs+vertices+1,limit=32*stride;
            uint64_t work=0,next_check=stride;
            size_t head=0,tail=0,capacity=vertices+1;
            auto push=[&](Vertex u){fifo[tail]=u;if(++tail==capacity)tail=0;inq[u]=1;};
            for(size_t at=begin;at<end;++at)push(members[at]);
            while(head!=tail) {
                if(++work>limit)return false;
                Vertex u=fifo[head];if(++head==capacity)head=0;inq[u]=0;
                for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                    if(++work>limit)return false;
                    const auto&e=g.arcs[j];if(component[e.to]!=c)continue;
                    Cost candidate;if(!checked_add(q[u],e.w,candidate))return false;
                    if(candidate<q[e.to]) {
                        q[e.to]=candidate;pred[e.to]=u;pw[e.to]=e.w;
                        if(!inq[e.to])push(e.to);
                    }
                }
                if(work>=next_check) {
                    for(size_t at=begin;at<end;++at)color[members[at]]=0;
                    for(size_t at=begin;at<end;++at) {
                        Vertex root=members[at];if(color[root])continue;
                        Vertex v=root;path.clear();
                        while(v!=NO_VERTEX && color[v]==0) {
                            if(++work>limit)return false;
                            color[v]=1;path.push_back(v);v=pred[v];
                        }
                        if(v!=NO_VERTEX && color[v]==1) {
                            const Vertex start=v;__int128 sum=0;
                            std::vector<Vertex> candidate_cycle;
                            do{
                                if(++work>limit)return false;
                                candidate_cycle.push_back(v);sum+=pw[v];v=pred[v];
                            }while(v!=start);
                            if(sum<0){
                                std::reverse(candidate_cycle.begin(),candidate_cycle.end());
                                cycle.swap(candidate_cycle);return true;
                            }
                        }
                        for(Vertex x:path)color[x]=2;
                    }
                    next_check=work+stride;
                }
            }
        }
        // q is an exact all-source distance inside c: real walks from zero
        // and no remaining violated internal arc. Previous components have
        // already supplied all possible incoming paths in phi.
        __int128 minimum=0;
        bool improved=false;
        for(size_t at=begin;at<end;++at) {
            Vertex u=members[at];
            if constexpr(SourceDistances) {
                if(phi[u]!=maximum) {
                    __int128 key=__int128(phi[u])-q[u];
                    if(!improved || key<minimum)minimum=key;
                    improved=true;
                }
            }else{
                if(phi[u]<q[u]){minimum=std::min(minimum,__int128(phi[u])-q[u]);improved=true;}
                else phi[u]=q[u];
            }
        }
        if(improved) {
            negsssp_radix::LazyHeap64<Vertex>heap;
            for(size_t at=begin;at<end;++at) {
                Vertex u=members[at];
                if(SourceDistances?phi[u]!=maximum:phi[u]<q[u])
                    heap.push(uint64_t(__int128(phi[u])-q[u]-minimum),u);
            }
            while(!heap.empty()) {
                auto entry=heap.pop();Vertex u=entry.value;
                if(entry.key!=uint64_t(__int128(phi[u])-q[u]-minimum))continue;
                for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                    const auto&e=g.arcs[j];if(component[e.to]!=c)continue;
                    Cost candidate;if(!checked_add(phi[u],e.w,candidate))return false;
                    if(candidate<phi[e.to]) {
                        phi[e.to]=candidate;
                        heap.push(uint64_t(__int128(candidate)-q[e.to]-minimum),e.to);
                    }
                }
            }
        }else if constexpr(SourceDistances)return false;
        for(size_t at=begin;at<end;++at) {
            Vertex u=members[at];
            for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                const auto&e=g.arcs[j];if(component[e.to]==c)continue;
                Cost candidate;if(!checked_add(phi[u],e.w,candidate))return false;
                if(candidate<phi[e.to])phi[e.to]=candidate;
            }
        }
    }
    for(Vertex u:reachable) {
        if constexpr(SourceDistances) {if(phi[u]==maximum || phi[g.source]!=0)return false;}
        else if(phi[u]>0)return false;
        for(Vertex j=g.first[u];j<g.first[u+1];++j) {
            const auto&e=g.arcs[j];if(__int128(phi[u])+e.w<phi[e.to])return false;
        }
    }
    return true;
}
#endif

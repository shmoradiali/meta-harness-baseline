#ifndef NEGSSSP_TREE_REPAIR_H
#define NEGSSSP_TREE_REPAIR_H

#include "graph_types.h"
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <vector>

#ifndef TREE_REPAIR_FACTOR
#define TREE_REPAIR_FACTOR 8
#endif

// Bounded Pape repair of source-path upper bounds. Caller supplies d[source]=0,
// d[u] equal to some real source-to-u path for each vertex in reachable, and
// infinity elsewhere. Source-reachability BFS tree labels provide these seeds.
// reachable is forward closed. No assumption about graph family or numbering.
// A true result is either a checked negative cycle or exact original distances.
// On false the caller must discard d and cycle, then use another algorithm.
template<class Graph>
bool bounded_tree_repair(const Graph&g,const std::vector<Vertex>&reachable,
                         std::size_t reachable_edges,std::vector<Cost>&d,
                         std::vector<Vertex>&cycle){
    static_assert(TREE_REPAIR_FACTOR>=1 && TREE_REPAIR_FACTOR<=1024);
    const uint64_t N=uint64_t(g.n)+uint64_t(reachable_edges)+1;
    const uint64_t limit=uint64_t(TREE_REPAIR_FACTOR)*N;
    uint64_t work=0,next_check=N;
    const Cost infinity=std::numeric_limits<Cost>::max();
    auto charge=[&](uint64_t amount){
        if(amount>limit-work)return false;
        work+=amount;return true;
    };
    cycle.clear();
    // All O(n) array initializations and initial queue entries are accounted.
    if(!charge(uint64_t(g.n)*3+reachable.size()))return false;
    std::vector<Vertex>pred(g.n,NO_VERTEX),queue(reachable.size()+1);
    std::vector<int32_t>pw(g.n,0);
    std::vector<uint8_t>state(g.n,0); // unseen, queued, previously popped
    size_t head=0,tail=0,capacity=queue.size();
    auto push_back=[&](Vertex u){
        queue[tail]=u;if(++tail==capacity)tail=0;state[u]=1;
    };
    auto push_front=[&](Vertex u){
        if(head==0)head=capacity;
        queue[--head]=u;state[u]=1;
    };
    for(Vertex u:reachable){if(d[u]==infinity)return false;push_back(u);}

    auto checked_cycle=[&](){
        // One full functional-predecessor traversal, including allocation,
        // state writes, parent scans, cycle sum and output reversal: O(n).
        if(!charge(uint64_t(g.n)*8+reachable.size()+1))return -1;
        std::vector<uint8_t>color(g.n,0);
        std::vector<Vertex>path;path.reserve(reachable.size());
        for(Vertex root:reachable){
            if(color[root])continue;
            path.clear();Vertex u=root;
            while(u!=NO_VERTEX && color[u]==0){
                color[u]=1;path.push_back(u);u=pred[u];
            }
            if(u!=NO_VERTEX && color[u]==1){
                Vertex start=u;__int128 total=0;
                do{cycle.push_back(u);total+=pw[u];u=pred[u];}while(u!=start);
                if(total<0){std::reverse(cycle.begin(),cycle.end());return 1;}
                cycle.clear();
            }
            for(Vertex v:path)color[v]=2;
        }
        return 0;
    };
    while(head!=tail){
        if(!charge(1))return false;
        Vertex u=queue[head];if(++head==capacity)head=0;state[u]=2;
        const Cost du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j){
            if(!charge(1))return false;
            const auto&e=g.arcs[j];const __int128 candidate=__int128(du)+e.w;
            // A capped negative walk can be wider than a simple path. Never
            // narrow it unsafely; abandon this optional method on overflow.
            if(candidate<std::numeric_limits<int64_t>::min() ||
               candidate>=std::numeric_limits<int64_t>::max())return false;
            if(candidate<d[e.to]){
                d[e.to]=Cost(candidate);pred[e.to]=u;pw[e.to]=e.w;
                if(state[e.to]!=1){
                    if(state[e.to]==2)push_front(e.to);else push_back(e.to);
                }
            }
        }
        if(work>=next_check){
            int result=checked_cycle();
            if(result<0)return false;
            if(result>0)return true;
            next_check=work+N;
        }
    }
    // Every finite label remains a source-walk length. Source zero and all
    // inequalities give matching lower bounds, hence exact shortest distances.
    if(d[g.source]!=0)return false;
    for(Vertex u:reachable){
        if(!charge(1) || d[u]==infinity)return false;
        for(size_t j=g.first[u];j<g.first[u+1];++j){
            if(!charge(1))return false;
            const auto&e=g.arcs[j];
            if(__int128(d[u])+e.w<d[e.to])return false;
        }
    }
    return true;
}
#endif

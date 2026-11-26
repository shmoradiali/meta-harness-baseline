#ifndef NEGSSSP_ORDERED_H
#define NEGSSSP_ORDERED_H
#include "graph_types.h"
#include <algorithm>
#include <limits>
#include <vector>

// Alternating (forward/reverse) Gauss--Seidel corrections. No convergence
// theorem is used for a time bound: each scan, vertex pass and predecessor
// traversal consumes a fixed linear budget. A failure keeps cycle empty.
template<unsigned Factor=16,bool Natural=false,bool TreeSeed=false,bool Split=false,class Graph>
bool bounded_ordered(const Graph& g,const std::vector<Vertex>& reached,
                     size_t reached_edges,std::vector<Cost>& d,
                     std::vector<Vertex>& cycle) {
    static_assert(Factor>=1 && Factor<=1024);
    cycle.clear();
    const Cost inf=std::numeric_limits<Cost>::max();
    const uint64_t stride=uint64_t(reached_edges)+reached.size()+1;
    const uint64_t limit=uint64_t(Factor)*stride;
    uint64_t work=0,next_check=stride;
    std::vector<Vertex> order(reached),rank(Split?g.n:0,NO_VERTEX),pred(g.n,NO_VERTEX),path;
    std::vector<int32_t> pw(g.n,0);
    std::vector<uint8_t> dirty(g.n,0),color(g.n,0);
    if constexpr(Natural){
        // CSR uses the complete native compressed-index range. A linear
        // membership pass orders reachable vertices without comparisons.
        for(Vertex u:reached)dirty[u]=1;
        order.clear();
        for(Vertex u=0;u<g.n;++u)if(dirty[u]){order.push_back(u);dirty[u]=0;}
    }
    if constexpr(Split)for(size_t at=0;at<order.size();++at)rank[order[at]]=at;
    d.assign(g.n,inf);d[g.source]=0;
    if constexpr(TreeSeed){
        // Discovery parents precede their children in reached, independently
        // of the optional relaxation order. Every assigned seed is a simple
        // real source path; no label from a prior failed attempt is retained.
        for(Vertex u:reached){
            for(Vertex j=g.first[u];j<g.first[u+1];++j){
                const auto& e=g.arcs[j];
                if(d[e.to]==inf){d[e.to]=d[u]+e.w;pred[e.to]=u;pw[e.to]=e.w;}
            }
        }
        for(Vertex u:reached)dirty[u]=Split?3:1;
    }else dirty[g.source]=Split?3:1;
    auto check_cycle=[&](){
        for(Vertex u:reached)color[u]=0;
        for(Vertex root:reached){
            if(++work>limit)return -1;
            if(color[root])continue;
            Vertex v=root;path.clear();
            while(v!=NO_VERTEX && color[v]==0){
                if(++work>limit)return -1;
                color[v]=1;path.push_back(v);v=pred[v];
            }
            if(v!=NO_VERTEX && color[v]==1){
                Vertex start=v;__int128 total=0;std::vector<Vertex> candidate;
                do{
                    if(++work>limit)return -1;
                    candidate.push_back(v);total+=pw[v];v=pred[v];
                }while(v!=start);
                if(total<0){
                    std::reverse(candidate.begin(),candidate.end());
                    cycle.swap(candidate);return 1;
                }
            }
            for(Vertex u:path)color[u]=2;
        }
        return 0;
    };
    for(;;){
        bool pending=false;
        for(unsigned reverse=0;reverse<2;++reverse){
            const uint8_t bit=Split?uint8_t(1u<<reverse):uint8_t(1);
            for(size_t at=0;at<order.size();++at){
                if(++work>limit)return false;
                Vertex u=order[reverse?order.size()-1-at:at];
                if(!(dirty[u]&bit))continue;
                dirty[u]&=~bit;
                const Cost du=d[u];
                for(Vertex j=g.first[u];j<g.first[u+1];++j){
                    if(++work>limit)return false;
                    const auto&e=g.arcs[j];
                    if constexpr(Split){
                        bool forward=rank[u]<=rank[e.to];
                        if(forward!=(reverse==0))continue;
                    }
                    Cost candidate;
                    if(__builtin_add_overflow(du,Cost(e.w),&candidate) ||
                       candidate<=-inf || candidate>=inf)return false;
                    if(candidate<d[e.to]){
                        d[e.to]=candidate;pred[e.to]=u;pw[e.to]=e.w;
                        dirty[e.to]=Split?3:1;
                    }
                }
            }
        }
        for(Vertex u:reached){if(++work>limit)return false;if(dirty[u])pending=true;}
        if(!pending)break;
        if(work>=next_check){
            int result=check_cycle();if(result<0)return false;if(result>0)return true;
            next_check=work+stride;
        }
    }
    // Attained real-walk labels plus source zero and all inequalities give
    // both directions of the shortest-distance equality.
    if(d[g.source]!=0)return false;
    for(Vertex u:reached){
        if(d[u]==inf)return false;
        for(Vertex j=g.first[u];j<g.first[u+1];++j){
            const auto&e=g.arcs[j];if(__int128(d[u])+e.w<d[e.to])return false;
        }
    }
    return true;
}
#endif

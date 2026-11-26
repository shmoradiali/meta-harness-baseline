#ifndef NEGSSSP_SCC_CORRECTION_H
#define NEGSSSP_SCC_CORRECTION_H
#include <algorithm>
#include <cstdint>
#include <limits>
#include <vector>

// Bounded reduced-cost SCC correction. Every phase is one linear graph pass.
// A negative reduced arc inside an SCC of nonpositive reduced arcs gives an
// actual negative cycle. Otherwise SCC-internal reduced arcs are all zero;
// shortest distances in their DAG condensation correct the current labels.
// Only a full feasibility certificate causes a potential to be accepted.
template<class Graph,class Vertex,class Cost>
bool certified_scc_correction(const Graph&g,const std::vector<Vertex>&reachable,
                             std::vector<Cost>&phi,std::vector<Vertex>&cycle,int attempts=4) {
    const Vertex none=std::numeric_limits<Vertex>::max();
    cycle.clear();
    attempts=std::max(0,std::min(attempts,4));
    // Intermediate correction labels may temporarily need more than 64 bits
    // on a graph with a negative cycle. Do not narrow until a checked feasible
    // potential has been found. Four fixed phases fit signed128; each phase
    // adds distances in a condensation whose paths lift to simple retained
    // paths, so min(label) drops by at most (n-1)*2^31 per phase.
    using Wide=__int128;
    std::vector<Wide>potential(g.n,0);
    if(phi.size()==g.n)for(Vertex u:reachable)potential[u]=Wide(phi[u]);
    struct Frame{Vertex u;decltype(g.first[0]+0) next;};
    std::vector<Vertex>discovery(g.n,none),low(g.n),component(g.n,none),tarjan,vertices;
    std::vector<uint8_t>active(g.n);
    std::vector<Frame>dfs;
    tarjan.reserve(reachable.size());dfs.reserve(reachable.size());vertices.reserve(reachable.size());
    for(int attempt=0;attempt<attempts;++attempt){
        auto reduced=[&](Vertex u,const auto&e){return Wide(e.w)+potential[u]-potential[e.to];};
        std::fill(discovery.begin(),discovery.end(),none);
        std::fill(active.begin(),active.end(),0);
        Vertex timestamp=0,components=0;
        tarjan.clear();dfs.clear();vertices.clear();
        std::vector<Vertex> component_begin;
        component_begin.reserve(reachable.size()+1);component_begin.push_back(0);
        auto enter=[&](Vertex u){
            discovery[u]=low[u]=timestamp++;active[u]=1;tarjan.push_back(u);dfs.push_back({u,g.first[u]});
        };
        for(Vertex root:reachable){
            if(discovery[root]!=none)continue;
            enter(root);
            while(!dfs.empty()){
                Frame &frame=dfs.back();const Vertex u=frame.u;
                if(frame.next<g.first[u+1]){
                    const auto&e=g.arcs[frame.next++];if(reduced(u,e)>0)continue;
                    if(discovery[e.to]==none){enter(e.to);continue;}
                    if(active[e.to])low[u]=std::min(low[u],discovery[e.to]);
                }else{
                    dfs.pop_back();
                    if(!dfs.empty())low[dfs.back().u]=std::min(low[dfs.back().u],low[u]);
                    if(low[u]==discovery[u]){
                        Vertex v;
                        do{v=tarjan.back();tarjan.pop_back();active[v]=0;component[v]=components;vertices.push_back(v);}while(v!=u);
                        ++components;component_begin.push_back(vertices.size());
                    }
                }
            }
        }
        Vertex negative_from=none,negative_to=none;
        for(Vertex u:reachable){
            for(auto j=g.first[u];j<g.first[u+1];++j){
                const auto&e=g.arcs[j];
                if(reduced(u,e)<0 && component[u]==component[e.to]){negative_from=u;negative_to=e.to;break;}
            }
            if(negative_from!=none)break;
        }
        if(negative_from!=none){
            // A BFS tree gives a simple nonpositive return path to close the
            // selected internal strictly negative arc. Its vertices are all
            // reachable, so this is a valid required cycle certificate.
            if(negative_from==negative_to){cycle.push_back(negative_from);return true;}
            std::vector<Vertex>parent(g.n,none),queue;
            queue.reserve(reachable.size());parent[negative_to]=negative_to;queue.push_back(negative_to);
            for(Vertex at=0;at<queue.size() && parent[negative_from]==none;++at){
                Vertex u=queue[at];
                for(auto j=g.first[u];j<g.first[u+1];++j){
                    const auto&e=g.arcs[j];
                    if(reduced(u,e)<=0 && component[e.to]==component[negative_from] && parent[e.to]==none){
                        parent[e.to]=u;queue.push_back(e.to);
                    }
                }
            }
            if(parent[negative_from]==none)return false; // Defensive only.
            for(Vertex u=negative_from;;u=parent[u]){cycle.push_back(u);if(u==negative_to)break;}
            std::reverse(cycle.begin(),cycle.end());
            // Strong certificate: explicitly sum actual original arc lengths,
            // choosing the minimum parallel arc for each listed step. This is
            // a linear total scan because each cycle vertex occurs once.
            Wide original_sum=0;
            for(Vertex at=0;at<cycle.size();++at){
                Vertex u=cycle[at],v=cycle[(at+1)%cycle.size()];
                int64_t best=std::numeric_limits<int64_t>::max();
                for(auto j=g.first[u];j<g.first[u+1];++j)
                    if(g.arcs[j].to==v)best=std::min(best,int64_t(g.arcs[j].w));
                if(best==std::numeric_limits<int64_t>::max()){cycle.clear();return false;}
                original_sum+=best;
            }
            if(original_sum<0)return true;
            cycle.clear();return false;
        }
        // Tarjan numbers sinks before their predecessors. Iterate components
        // in reverse numerical order to relax retained condensation arcs.
        std::vector<Wide>level(components,0);
        for(Vertex c=components;c>0;--c){
            Vertex id=c-1;
            for(Vertex k=component_begin[id];k<component_begin[id+1];++k){
                Vertex u=vertices[k];
                for(auto j=g.first[u];j<g.first[u+1];++j){
                    const auto&e=g.arcs[j];Vertex dest=component[e.to];
                    if(dest!=id && reduced(u,e)<=0)
                        level[dest]=std::min(level[dest],Wide(level[id]+reduced(u,e)));
                }
            }
        }
        for(Vertex u:reachable)potential[u]+=level[component[u]];
        bool feasible=true;
        for(Vertex u:reachable){
            for(auto j=g.first[u];j<g.first[u+1];++j){
                const auto&e=g.arcs[j];if(Wide(e.w)+potential[u]-potential[e.to]<0){feasible=false;break;}
            }
            if(!feasible)break;
        }
        if(feasible){
            for(Vertex u:reachable)
                if(potential[u]<Wide(std::numeric_limits<Cost>::lowest()) ||
                   potential[u]>Wide(std::numeric_limits<Cost>::max()))return false;
            phi.assign(g.n,0);
            for(Vertex u:reachable)phi[u]=Cost(potential[u]);
            return true;
        }
    }
    return false;
}
#endif

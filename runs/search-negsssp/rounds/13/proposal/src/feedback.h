#ifndef NEGSSSP_FEEDBACK_PORTAL_H
#define NEGSSSP_FEEDBACK_PORTAL_H
#include "graph_types.h"
#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <vector>

// Only the endpoints of at most eight DFS back arcs become portals. All
// lengths below remain private signed64/128 values, never original Arc32.
#ifndef FEEDBACK_PORTAL_MAX_BACKARCS
#define FEEDBACK_PORTAL_MAX_BACKARCS 8
#endif
#ifndef FEEDBACK_PORTAL_WORK_FACTOR
#define FEEDBACK_PORTAL_WORK_FACTOR 256
#endif
static_assert(FEEDBACK_PORTAL_MAX_BACKARCS>=1 && FEEDBACK_PORTAL_MAX_BACKARCS<=8);
static_assert(FEEDBACK_PORTAL_WORK_FACTOR>=1 && FEEDBACK_PORTAL_WORK_FACTOR<=1024);
struct FeedbackArc {Vertex from,index;};
struct FeedbackDAGData {
    bool eligible=true;
    Vertex negative_selfloop=NO_VERTEX;
    std::vector<FeedbackArc> back;
    std::vector<Vertex> rank; // increasing DFS finish rank, only reached entries used
};
struct FeedbackPortalStats {
    const char* result="unstarted";
    uint64_t backarcs=0,portals=0,work=0,limit=0,closures=0,lifted_arcs=0;
};

// Independent acquisition is kept for direct structural-oracle tests. The
// production traversal acquires the same data inside decompose_full_scc.
template<class Graph>
FeedbackDAGData acquire_feedback_dag(const Graph& g) {
    constexpr Vertex active=Vertex(1)<<31;
    FeedbackDAGData data;data.rank.assign(g.n,NO_VERTEX);
    std::vector<Vertex> cursor(g.n),stack;
    stack.push_back(g.source);cursor[g.source]=g.first[g.source];
    data.rank[g.source]=active;Vertex finished=0;
    while(!stack.empty()) {
        const Vertex u=stack.back();
        if(cursor[u]!=g.first[u+1]) {
            const Vertex j=cursor[u]++;const auto&e=g.arcs[j];const Vertex v=e.to;
            if(v==u) {
                if(e.w<0){data.negative_selfloop=u;return data;}
                continue;
            }
            if(data.rank[v]==NO_VERTEX) {
                data.rank[v]=active;cursor[v]=g.first[v];stack.push_back(v);
            } else if(data.rank[v]==active && data.eligible) {
                if(data.back.size()==FEEDBACK_PORTAL_MAX_BACKARCS) {
                    data.eligible=false;data.back.clear();
                }else data.back.push_back({u,j});
            }
            continue;
        }
        stack.pop_back();data.rank[u]=finished++;
    }
    if(!data.eligible || data.back.empty())data.rank.clear();
    return data;
}

// Exact portal closure for the DAG obtained by deleting every DFS back arc.
// A false return does not modify either public output, including on budget
// misses, rank/overflow/certificate failure, or unsuccessful cycle lifting.
template<class Graph>
bool bounded_feedback_portals(const Graph& g,const std::vector<Vertex>& reached,
                             size_t reached_edges,const FeedbackDAGData& data,
                             std::vector<Cost>& answer,std::vector<Vertex>& cycle,
                             FeedbackPortalStats* statistics=nullptr) {
    FeedbackPortalStats local;auto& stats=statistics?*statistics:local;
    stats={};stats.result="structure";stats.backarcs=data.back.size();
    if(!data.eligible || data.back.empty() ||
       data.back.size()>FEEDBACK_PORTAL_MAX_BACKARCS || data.rank.size()!=g.n)return false;
    const uint64_t stride=uint64_t(g.n)+reached_edges+1;
    const uint64_t limit=FEEDBACK_PORTAL_WORK_FACTOR*stride;
    stats.limit=limit;stats.result="budget";
    auto charge=[&](uint64_t amount=1){
        if(amount>limit-stats.work)return false;
        stats.work+=amount;return true;
    };
    constexpr Cost infinity=std::numeric_limits<Cost>::max();
    constexpr __int128 huge=__int128(1)<<120;
    if(!charge(g.n+reached.size()))return false;
    std::vector<Vertex> order(reached.size(),NO_VERTEX);
    for(Vertex u:reached) {
        if(data.rank[u]>=reached.size() || order[data.rank[u]]!=NO_VERTEX) {
            stats.result="rank";return false;
        }
        order[data.rank[u]]=u;
    }
    constexpr size_t capacity=2*FEEDBACK_PORTAL_MAX_BACKARCS+1;
    std::array<Vertex,capacity> portal{};size_t portals=1;portal[0]=g.source;
    auto portal_id=[&](Vertex u){
        for(size_t p=0;p<portals;++p)if(portal[p]==u)return p;
        portal[portals]=u;return portals++;
    };
    for(const auto& b:data.back) {
        if(!charge())return false;
        if(b.from>=g.n || b.index<g.first[b.from] || b.index>=g.first[b.from+1]) {
            stats.result="backarc";return false;
        }
        const Vertex v=g.arcs[b.index].to;
        if(v==b.from || data.rank[v]<=data.rank[b.from]) {
            stats.result="backarc";return false;
        }
        portal_id(b.from);portal_id(v);
    }
    stats.portals=portals;
    std::vector<Cost> distance;
    std::vector<Vertex> parent,edge;
    auto dag_pass=[&](Vertex start,bool parents){
        if(!charge(g.n))return false;
        distance.assign(g.n,infinity);distance[start]=0;
        if(parents) {
            if(!charge(2*uint64_t(g.n)))return false;
            parent.assign(g.n,NO_VERTEX);edge.assign(g.n,NO_VERTEX);
        }
        for(size_t at=order.size();at>0;--at) {
            if(!charge())return false;
            const Vertex u=order[at-1];if(distance[u]==infinity)continue;
            for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                if(!charge())return false;
                const auto&e=g.arcs[j];if(data.rank[e.to]>=data.rank[u])continue;
                Cost candidate;
                if(__builtin_add_overflow(distance[u],Cost(e.w),&candidate) || candidate==infinity) {
                    stats.result="range";return false;
                }
                if(candidate<distance[e.to]) {
                    distance[e.to]=candidate;
                    if(parents){parent[e.to]=u;edge[e.to]=j;}
                }
            }
        }
        return true;
    };
    struct CoreArc {size_t from,to;Cost weight;Vertex original=NO_VERTEX;};
    std::vector<CoreArc> core;core.reserve(portals*portals+data.back.size());
    for(size_t p=0;p<portals;++p) {
        if(!dag_pass(portal[p],false))return false;
        ++stats.closures;
        for(size_t q=0;q<portals;++q)if(p!=q && distance[portal[q]]!=infinity)
            core.push_back({p,q,distance[portal[q]],NO_VERTEX});
    }
    for(const auto& b:data.back)core.push_back({portal_id(b.from),portal_id(g.arcs[b.index].to),g.arcs[b.index].w,b.index});
    std::array<__int128,capacity> core_distance;core_distance.fill(huge);core_distance[0]=0;
    std::array<size_t,capacity> predecessor;predecessor.fill(size_t(-1));
    size_t changed=size_t(-1);
    for(size_t pass=0;pass<portals;++pass) {
        changed=size_t(-1);
        for(size_t i=0;i<core.size();++i) {
            if(!charge())return false;
            const auto&e=core[i];if(core_distance[e.from]==huge)continue;
            const __int128 candidate=core_distance[e.from]+e.weight;
            if(candidate<core_distance[e.to]) {
                core_distance[e.to]=candidate;predecessor[e.to]=i;changed=e.to;
            }
        }
        if(changed==size_t(-1))break;
    }
    if(changed!=size_t(-1)) {
        size_t v=changed;
        for(size_t step=0;step<portals;++step) {
            if(!charge() || predecessor[v]==size_t(-1))return false;
            v=core[predecessor[v]].from;
        }
        const size_t root=v;std::vector<size_t> core_cycle;__int128 total=0;
        do{
            if(!charge() || predecessor[v]==size_t(-1) || core_cycle.size()>=portals)return false;
            const size_t i=predecessor[v];core_cycle.push_back(i);total+=core[i].weight;v=core[i].from;
        }while(v!=root);
        if(total>=0){stats.result="core-cycle";return false;}
        std::reverse(core_cycle.begin(),core_cycle.end());
        if(!charge(g.n))return false;
        std::vector<size_t> position(g.n,size_t(-1));
        std::vector<Vertex> path;std::vector<__int128> prefix;
        const Vertex first=portal[core[core_cycle.front()].from];
        path.push_back(first);prefix.push_back(0);position[first]=0;
        auto lift_arc=[&](Vertex u,Vertex j){
            if(!charge())return -1;
            ++stats.lifted_arcs;
            if(path.empty() || path.back()!=u || j<g.first[u] || j>=g.first[u+1])return -1;
            const auto&e=g.arcs[j];const Vertex next=e.to;
            const __int128 sum=prefix.back()+e.w;
            const size_t old=position[next];
            if(old==size_t(-1)) {
                position[next]=path.size();path.push_back(next);prefix.push_back(sum);return 0;
            }
            // Stack vertices are distinct. This is one actual simple cycle;
            // discard it only when nonnegative, charging every popped vertex.
            if(sum-prefix[old]<0) {
                std::vector<Vertex> result(path.begin()+old,path.end());
                cycle.swap(result);stats.result="cycle";return 1;
            }
            while(path.size()>old+1) {
                if(!charge())return -1;
                position[path.back()]=size_t(-1);path.pop_back();prefix.pop_back();
            }
            return 0;
        };
        std::vector<FeedbackArc> segment;
        for(size_t i:core_cycle) {
            const auto&e=core[i];
            if(e.original!=NO_VERTEX) {
                const int status=lift_arc(portal[e.from],e.original);
                if(status)return status>0;
                continue;
            }
            if(!dag_pass(portal[e.from],true))return false;
            if(distance[portal[e.to]]!=e.weight){stats.result="lift-distance";return false;}
            segment.clear();Vertex u=portal[e.to];
            while(u!=portal[e.from]) {
                if(!charge() || parent[u]==NO_VERTEX || segment.size()>=reached.size())return false;
                segment.push_back({parent[u],edge[u]});u=parent[u];
            }
            for(size_t at=segment.size();at>0;--at) {
                const auto& b=segment[at-1];const int status=lift_arc(b.from,b.index);
                if(status)return status>0;
            }
        }
        stats.result="lift-cycle";return false;
    }
    if(!charge(g.n))return false;
    std::vector<Cost> result(g.n,infinity);
    for(size_t p=0;p<portals;++p) {
        if(core_distance[p]<=std::numeric_limits<Cost>::min() || core_distance[p]>=infinity) {
            stats.result="range";return false;
        }
        result[portal[p]]=Cost(core_distance[p]);
    }
    for(size_t at=order.size();at>0;--at) {
        if(!charge())return false;
        const Vertex u=order[at-1];if(result[u]==infinity)continue;
        for(Vertex j=g.first[u];j<g.first[u+1];++j) {
            if(!charge())return false;
            const auto&e=g.arcs[j];if(data.rank[e.to]>=data.rank[u])continue;
            Cost candidate;
            if(__builtin_add_overflow(result[u],Cost(e.w),&candidate) || candidate==infinity) {
                stats.result="range";return false;
            }
            if(candidate<result[e.to])result[e.to]=candidate;
        }
    }
    if(result[g.source]!=0){stats.result="certificate";return false;}
    for(Vertex u:reached) {
        if(!charge())return false;
        if(result[u]==infinity){stats.result="certificate";return false;}
        for(Vertex j=g.first[u];j<g.first[u+1];++j) {
            if(!charge())return false;
            const auto&e=g.arcs[j];
            if(__int128(result[u])+e.w<result[e.to]) {stats.result="certificate";return false;}
        }
    }
    answer.swap(result);cycle.clear();stats.result="distances";return true;
}
#endif

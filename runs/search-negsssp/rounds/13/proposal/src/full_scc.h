#ifndef NEGSSSP_FULL_SCC_H
#define NEGSSSP_FULL_SCC_H
#include "graph_types.h"
#include "zero_partition.h"
#ifdef FEEDBACK_PORTAL_ACQUIRE
#include "feedback.h"
#endif
#include <algorithm>
#include <cstdint>
#include <limits>
#include <numeric>
#include <vector>

// Source reachability, simple source-tree seeds, and full SCCs are obtained
// in ONE DFS. Native counts are safe because n,m<=INT32_MAX.
struct FullSCCData {
    Vertex components=0,negative_selfloop=NO_VERTEX;
    size_t reachable_edges=0;
    bool reachable_negative=false;
#ifdef ZERO_QUOTIENT_FILTER
    bool zero_return=false;
    ZeroQuotientPartition zero_partition;
#endif
#ifdef FEEDBACK_PORTAL_ACQUIRE
    FeedbackDAGData feedback;
#endif
    std::vector<Vertex> reachable,component,first,members;
};
// Iterative Tarjan alternative. Low links are independent of completed IDs;
// the same active preorder tag separates pending vertices from completed SCCs.
template<class Graph>
FullSCCData decompose_full_scc(const Graph& g,std::vector<Cost>& seeds) {
    const Vertex n=g.n;FullSCCData data;
    data.component.assign(n,NO_VERTEX);data.reachable.reserve(n);
    constexpr Vertex active=Vertex(1)<<31;
    std::vector<Vertex> low(n),cursor(n),dfs,pending;
#ifdef ZERO_QUOTIENT_FILTER
    auto& z=data.zero_partition;
    std::vector<Vertex> zlow,zpending;
    Vertex zero_singletons=0;
    // Before the first proper zero back edge, all finished zero SCCs are
    // singleton and its pending stack is exactly the shared DFS call stack.
    // Allocate the auxiliary state only when this necessary condition holds.
    auto begin_zero=[&](){
        data.zero_return=true;z.component.assign(n,NO_VERTEX);zlow.resize(n);
        z.components=zero_singletons;z.members.reserve(n);z.members.resize(zero_singletons);
        z.first.reserve(size_t(n)+1);
        z.first.resize(size_t(zero_singletons)+1);
        std::iota(z.first.begin(),z.first.end(),Vertex(0));
        for(Vertex i=0;i<data.reachable.size();++i) {
            Vertex v=data.reachable[i];zlow[v]=i;
            if(cursor[v]&active) {
                Vertex c=cursor[v]&~active;z.component[v]=c;z.members[c]=v;
            }else z.component[v]=i|active;
        }
        zpending=dfs;zpending.reserve(n);
    };
#endif
    dfs.reserve(n);pending.reserve(n);
    seeds.assign(n,std::numeric_limits<Cost>::max());seeds[g.source]=0;
    Vertex count=0;
#ifdef FEEDBACK_PORTAL_ACQUIRE
    Vertex feedback_finished=0;
#endif
    auto discover=[&](Vertex u){
#ifdef ZERO_QUOTIENT_FILTER
        if(data.zero_return){zlow[u]=count;z.component[u]=count|active;zpending.push_back(u);}
#endif
        low[u]=count;data.component[u]=(count++)|active;cursor[u]=g.first[u];
        dfs.push_back(u);pending.push_back(u);data.reachable.push_back(u);
    };
    discover(g.source);
    while(!dfs.empty()) {
        const Vertex u=dfs.back();
        if(cursor[u]!=g.first[u+1]) {
            const auto& e=g.arcs[cursor[u]++];++data.reachable_edges;
            if(e.w<0) {
                data.reachable_negative=true;
                if(e.to==u){data.negative_selfloop=u;return data;}
            }
            const Vertex v=e.to;
            if(data.component[v]==NO_VERTEX){seeds[v]=seeds[u]+e.w;discover(v);}
            else {
#ifdef FEEDBACK_PORTAL_ACQUIRE
                // An already discovered row with no completion tag is an
                // actual DFS ancestor, not merely a pending Tarjan vertex.
                if(data.feedback.eligible && v!=u && !(cursor[v]&active)) {
                    if(data.feedback.back.size()==FEEDBACK_PORTAL_MAX_BACKARCS) {
                        data.feedback.eligible=false;data.feedback.back.clear();
                    }else data.feedback.back.push_back({u,Vertex(cursor[u]-1)});
                }
#endif
#ifdef ZERO_QUOTIENT_FILTER
                // Tree edges are zero by their seed definition. Non-tree
                // zero arcs therefore give a second Tarjan traversal with
                // precisely the same DFS call-stack and row cursors.
                if(seeds[u]+Cost(e.w)==seeds[v]) {
                    if(!data.zero_return && v!=u && !(cursor[v]&active))begin_zero();
                    if(data.zero_return && (z.component[v]&active))
                        zlow[u]=std::min(zlow[u],z.component[v]&~active);
                }
#endif
                if(data.component[v]&active)low[u]=std::min(low[u],data.component[v]&~active);
            }
            continue;
        }
        dfs.pop_back();
#ifdef ZERO_QUOTIENT_FILTER
        // Live row cursors are <=m<=INT32_MAX. Only completed DFS rows carry
        // this bit, and they are never read again by the traversal loop.
        // Until activation, a completed cursor stores the singleton's zero
        // SCC finish order, preserving standalone Tarjan's IDs and pop order.
        cursor[u]=data.zero_return?(cursor[u]|active):(zero_singletons++|active);
        if(data.zero_return) {
            if(zlow[u]==(z.component[u]&~active)) {
                Vertex v;
                do{v=zpending.back();zpending.pop_back();z.component[v]=z.components;z.members.push_back(v);}while(v!=u);
                ++z.components;z.first.push_back(Vertex(z.members.size()));
            }
            if(!dfs.empty())zlow[dfs.back()]=std::min(zlow[dfs.back()],zlow[u]);
        }
#endif
        if(low[u]==(data.component[u]&~active)) {
            Vertex v;
            do{v=pending.back();pending.pop_back();data.component[v]=data.components;}while(v!=u);
            ++data.components;
        }
        // If this child just completed an SCC, low[u] is its own preorder,
        // later than its parent; the unconditional min cannot lower parent.
        if(!dfs.empty())low[dfs.back()]=std::min(low[dfs.back()],low[u]);
#ifdef FEEDBACK_PORTAL_ACQUIRE
        // low[u] has now had its LAST Tarjan use. A popped frame is never
        // used as a parent again; non-tree arcs inspect component preorder.
        // Reuse the dead slot for finish rank without another n-vector.
        low[u]=feedback_finished++;
#ifndef ZERO_QUOTIENT_FILTER
        cursor[u]|=active;
#endif
#endif
    }
#ifdef FEEDBACK_PORTAL_ACQUIRE
    if(data.feedback.eligible && !data.feedback.back.empty())data.feedback.rank=std::move(low);
#endif
    data.first.assign(size_t(data.components)+1,0);
    for(Vertex u:data.reachable)++data.first[data.component[u]+1];
    for(Vertex c=0;c<data.components;++c)data.first[c+1]+=data.first[c];
    auto next=data.first;data.members.resize(data.reachable.size());
    for(Vertex u:data.reachable)data.members[next[data.component[u]]++]=u;
    return data;
}

// Direct source-label correction in full-graph condensation order. Unlike the
// round-7 engine this does not compute all-source q or run a local radix heap.
// Every finite label starts at a real incoming source-path length, and every
// decrease appends an original arc. Work is bounded independently for each SCC.
#ifndef SCC_DIRECT_FACTOR
#define SCC_DIRECT_FACTOR 32
#endif
#ifndef SCC_DIRECT_MODE
#define SCC_DIRECT_MODE 0 // 0 FIFO, 1 Pape, 2 small-label-first
#endif
template<bool SourceDistances=false,class Graph>
bool certified_full_scc(const Graph& g,const FullSCCData& data,
                        std::vector<Cost>& d,std::vector<Vertex>& cycle) {
    static_assert(SourceDistances,"Direct engine is a source-distance solver");
    static_assert(SCC_DIRECT_FACTOR>=1 && SCC_DIRECT_FACTOR<=1024);
    static_assert(SCC_DIRECT_MODE>=0 && SCC_DIRECT_MODE<=2);
    cycle.clear();
    if(data.components==1)return false;
    const Cost infinity=std::numeric_limits<Cost>::max();
    const auto& reachable=data.reachable;
    const auto& component=data.component;
    const auto& first=data.first;
    const auto& members=data.members;
    d.assign(g.n,infinity);d[g.source]=0;
    std::vector<Vertex> pred(g.n,NO_VERTEX),fifo(reachable.size()+1),path;
    std::vector<int32_t> pw(g.n,0);
    std::vector<uint8_t> state(g.n,0),color(g.n,0);
    auto checked_add=[&](Cost a,int32_t w,Cost& b){
        return !__builtin_add_overflow(a,Cost(w),&b) && b!=infinity;
    };
    for(Vertex backwards=data.components;backwards>0;--backwards) {
        const Vertex c=backwards-1;
        const size_t begin=first[c],end=first[c+1],vertices=end-begin;
        uint64_t arcs=0;
        for(size_t at=begin;at<end;++at) {
            Vertex u=members[at];arcs+=g.first[u+1]-g.first[u];
        }
        const uint64_t stride=arcs+vertices+1,limit=SCC_DIRECT_FACTOR*stride;
        uint64_t work=0,next_check=stride;
        size_t head=0,tail=0,capacity=vertices+1;
        auto push_back=[&](Vertex u){fifo[tail]=u;if(++tail==capacity)tail=0;state[u]=1;};
        auto push_front=[&](Vertex u){if(head==0)head=capacity;fifo[--head]=u;state[u]=1;};
        for(size_t at=begin;at<end;++at) {
            Vertex u=members[at];if(d[u]!=infinity)push_back(u);
        }
        if(head==tail)return false;
        while(head!=tail) {
            if(++work>limit)return false;
            Vertex u=fifo[head];if(++head==capacity)head=0;state[u]=2;
            const Cost du=d[u];
            for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                if(++work>limit)return false;
                const auto&e=g.arcs[j];if(component[e.to]!=c)continue;
                Cost candidate;if(!checked_add(du,e.w,candidate))return false;
                if(candidate<d[e.to]) {
                    d[e.to]=candidate;pred[e.to]=u;pw[e.to]=e.w;
                    if(state[e.to]!=1) {
                        if constexpr(SCC_DIRECT_MODE==1) {
                            if(state[e.to]==2)push_front(e.to);else push_back(e.to);
                        } else if constexpr(SCC_DIRECT_MODE==2) {
                            if(head!=tail && candidate<d[fifo[head]])push_front(e.to);else push_back(e.to);
                        } else push_back(e.to);
                    }
                }
            }
            if(work>=next_check) {
                // A full predecessor sweep and color reset are paid locally.
                // No output is committed until a complete negative sum exists.
                if(4*vertices+1>limit-work)return false;
                work+=4*vertices+1;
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
        // Queue exhaustion certifies all internal inequalities: all finite
        // entries were queued, and every later decrease queued its destination.
        // Condensation order means no later SCC can improve an entry here.
        for(size_t at=begin;at<end;++at) {
            Vertex u=members[at];if(d[u]==infinity)return false;
            for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                const auto&e=g.arcs[j];if(component[e.to]==c)continue;
                Cost candidate;if(!checked_add(d[u],e.w,candidate))return false;
                if(candidate<d[e.to])d[e.to]=candidate;
            }
        }
    }
    if(d[g.source]!=0)return false;
    for(Vertex u:reachable) {
        if(d[u]==infinity)return false;
        for(Vertex j=g.first[u];j<g.first[u+1];++j) {
            const auto&e=g.arcs[j];if(__int128(d[u])+e.w<d[e.to])return false;
        }
    }
    return true;
}
#endif

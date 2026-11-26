#ifndef NEGSSSP_FANOUT_H
#define NEGSSSP_FANOUT_H
#include "graph_types.h"
#include <algorithm>
#include <cstdio>
#include <limits>
#include <vector>

#ifndef FANOUT_FACTOR
#define FANOUT_FACTOR 64
#endif
#ifndef FANOUT_CHAINS
#define FANOUT_CHAINS 0
#endif
#ifndef FANOUT_CYCLES
#define FANOUT_CYCLES 1
#endif
#ifndef FANOUT_FRACTION
#define FANOUT_FRACTION 8
#endif
struct FanoutStats {
 size_t reached=0,edges=0,removed=0,branching=0,vertices=0,arcs=0;
 uint64_t work=0,limit=0;const char*result="unstarted";
 void print()const{
  std::fprintf(stderr,"fanout reached=%zu edges=%zu removed=%zu branching=%zu reduced=%zu/%zu work=%llu/%llu result=%s\n",reached,edges,removed,branching,vertices,arcs,(unsigned long long)work,(unsigned long long)limit,result);
 }
};
// Suppress original indegree-one vertices, including vertices with fanout. A
// unique-parent forest gives one retained root and real path offset per removed
// vertex. Every original arc with retained head becomes one reduced arc, so
// contraction never creates more than m arcs. A simple
// reduced cycle uses one arc per retained tail, so its selected tree interiors
// are disjoint even though arbitrary arcs sharing a tail may share prefixes.
template<class Graph>
bool bounded_fanout(const Graph&g,const std::vector<Vertex>&reached,size_t reached_edges,
                    std::vector<Cost>&answer,std::vector<Vertex>&cycle,FanoutStats*stats=nullptr){
 static_assert(FANOUT_CHAINS==0 || FANOUT_CHAINS==1);
 static_assert(FANOUT_CYCLES==0 || FANOUT_CYCLES==1);
 static_assert(FANOUT_FACTOR>=1 && FANOUT_FACTOR<=1024);
 static_assert(FANOUT_FRACTION>=1 && FANOUT_FRACTION<=1024);
 FanoutStats local;if(!stats)stats=&local;*stats={};
 stats->reached=reached.size();stats->edges=reached_edges;cycle.clear();
 auto fail=[&](const char*why){stats->result=why;return false;};
 if constexpr(!FANOUT_CHAINS){
  bool possible=false;
  for(Vertex u:reached)if(u!=g.source && g.first[u+1]-g.first[u]!=1){possible=true;break;}
  if(!possible)return fail("only-chain-degrees");
 }
 std::vector<Vertex>indegree(g.n,0),map(g.n,NO_VERTEX),original;
 for(const auto&e:g.arcs)++indegree[e.to];
 original.reserve(reached.size());
 for(Vertex u:reached){
  if(u==g.source || indegree[u]!=1){map[u]=Vertex(original.size());original.push_back(u);}
  else {++stats->removed;if(g.first[u+1]-g.first[u]!=1)++stats->branching;}
 }
 if(!stats->branching && !FANOUT_CHAINS)return fail("only-chains");
 if(stats->removed*FANOUT_FRACTION<reached.size())return fail("few-unique-incoming");
 const Vertex n=Vertex(original.size()),source=map[g.source];
 struct Edge{Vertex to,tail;Cost weight;};
 std::vector<Vertex>first(size_t(n)+1),owner(g.n,NO_VERTEX),stack;
 std::vector<Cost>offset(g.n,0);
 std::vector<Vertex>parent(FANOUT_CYCLES?g.n:0,NO_VERTEX);
 std::vector<Edge>arcs;arcs.reserve(reached_edges-stats->removed);
 stack.reserve(stats->removed+1);
 for(Vertex at=0;at<n;++at){
  const Vertex old=original[at];owner[old]=at;stack.push_back(old);
  while(!stack.empty()){
   Vertex u=stack.back();stack.pop_back();
   for(Vertex j=g.first[u];j<g.first[u+1];++j){
    const auto&e=g.arcs[j];Cost value;
    if(__builtin_add_overflow(offset[u],Cost(e.w),&value))return fail("numeric");
    if(map[e.to]==NO_VERTEX){
     // No duplicate discovery: suppressed head has one original incoming arc.
     if(owner[e.to]!=NO_VERTEX)return fail("not-forest");
     owner[e.to]=at;offset[e.to]=value;
     if constexpr(FANOUT_CYCLES)parent[e.to]=u;
     stack.push_back(e.to);
    }else arcs.push_back({map[e.to],u,value});
   }
  }
  first[at+1]=Vertex(arcs.size());
 }
 stats->vertices=n;stats->arcs=arcs.size();
 const Cost inf=std::numeric_limits<Cost>::max();
 const uint64_t limit=uint64_t(FANOUT_FACTOR)*(uint64_t(n)+arcs.size()+1);
 stats->limit=limit;
 const uint64_t stride=uint64_t(n)+arcs.size()+1;uint64_t next_check=stride;
 auto charge=[&](){return ++stats->work<=limit;};
 std::vector<Cost>d(n,inf);std::vector<Vertex>queue(size_t(n)+1);
 std::vector<uint8_t>state(n,0);size_t head=0,tail=0;const size_t capacity=queue.size();
 auto back=[&](Vertex u){queue[tail]=u;if(++tail==capacity)tail=0;state[u]=1;};
 auto front=[&](Vertex u){if(head==0)head=capacity;queue[--head]=u;state[u]=1;};
 std::vector<Vertex>pred(FANOUT_CYCLES?n:0,NO_VERTEX),pred_arc(FANOUT_CYCLES?n:0,NO_VERTEX),path;
 std::vector<uint8_t>color(FANOUT_CYCLES?n:0,0);
 auto expand_cycle=[&](const std::vector<Vertex>&reduced){
  std::vector<Vertex>candidate,part;
  for(size_t at=0;at<reduced.size();++at){
   Vertex u=reduced[at],v=reduced[(at+1)%reduced.size()];
   if(pred[v]!=u)return false;
   const auto&e=arcs[pred_arc[v]];
   Vertex cur=e.tail;part.clear();
   while(cur!=original[u]){
    if(cur==NO_VERTEX || map[cur]!=NO_VERTEX || owner[cur]!=u)return false;
    part.push_back(cur);cur=parent[cur];
   }
   candidate.push_back(original[u]);
   candidate.insert(candidate.end(),part.rbegin(),part.rend());
  }
  // Independent original certificate: distinct vertices and a minimum actual
  // arc for every consecutive pair. Their sum is <= selected reduced lengths.
  std::vector<uint8_t>seen(g.n,0);__int128 total=0;
  for(size_t at=0;at<candidate.size();++at){
   Vertex u=candidate[at],v=candidate[(at+1)%candidate.size()];
   if(seen[u])return false;
   seen[u]=1;
   Cost best=std::numeric_limits<Cost>::max();
   for(Vertex j=g.first[u];j<g.first[u+1];++j)if(g.arcs[j].to==v)best=std::min(best,Cost(g.arcs[j].w));
   if(best==std::numeric_limits<Cost>::max())return false;
   total+=best;
  }
  if(total>=0)return false;
  cycle.swap(candidate);return true;
 };
 auto check_cycle=[&](){
  for(Vertex u=0;u<n;++u){if(!charge())return -1;color[u]=0;}
  for(Vertex root=0;root<n;++root){
   if(!charge())return -1;
   if(color[root])continue;
   Vertex v=root;path.clear();
   while(v!=NO_VERTEX && color[v]==0){
    if(!charge())return -1;
    color[v]=1;path.push_back(v);v=pred[v];
   }
   if(v!=NO_VERTEX && color[v]==1){
    Vertex start=v;__int128 total=0;std::vector<Vertex>candidate;
    do{
     if(!charge())return -1;
     candidate.push_back(v);total+=arcs[pred_arc[v]].weight;v=pred[v];
    }while(v!=start);
    if(total<0){std::reverse(candidate.begin(),candidate.end());return expand_cycle(candidate)?1:-2;}
   }
   for(Vertex u:path){if(!charge())return -1;color[u]=2;}
  }
  return 0;
 };
 d[source]=0;back(source);
 while(head!=tail){
  if(!charge())return fail("budget");
  Vertex u=queue[head];if(++head==capacity)head=0;state[u]=2;
  Cost du=d[u];
  for(Vertex j=first[u];j<first[u+1];++j){
   if(!charge())return fail("budget");
   const auto&e=arcs[j];Cost candidate;
   if(__builtin_add_overflow(du,e.weight,&candidate) || candidate==inf)return fail("numeric");
   if(candidate<d[e.to]){
    d[e.to]=candidate;
    if constexpr(FANOUT_CYCLES){pred[e.to]=u;pred_arc[e.to]=j;}
    if(state[e.to]!=1){if(state[e.to]==2)front(e.to);else back(e.to);}
   }
  }
  if constexpr(FANOUT_CYCLES){
   if(stats->work>=next_check){
    int result=check_cycle();
    if(result<0)return fail(result==-1?"budget":"cycle-expansion");
    if(result>0){stats->result="cycle";return true;}
    next_check=stats->work+stride;
   }
  }
 }
 // All assigned labels are attained source walks, since every reduced arc is
 // the real root-to-tail path followed by one original arc. Reconstruct each
 // suppressed label by its real unique-root prefix. Certify the ORIGINAL graph.
 answer.assign(g.n,inf);
 for(Vertex u:reached){
  if(owner[u]==NO_VERTEX || d[owner[u]]==inf)return fail("not-finite");
  Cost value;
  if(__builtin_add_overflow(d[owner[u]],offset[u],&value) || value==inf)return fail("numeric");
  answer[u]=value;
 }
 if(answer[g.source]!=0)return fail("source-not-zero");
 for(Vertex u:reached)for(Vertex j=g.first[u];j<g.first[u+1];++j){
  const auto&e=g.arcs[j];if(__int128(answer[u])+e.w<answer[e.to])return fail("infeasible");
 }
 stats->result="distances";return true;
}
#endif

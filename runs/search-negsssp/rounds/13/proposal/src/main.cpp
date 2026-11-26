#include <algorithm>
#include <immintrin.h>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <map>
#include <memory>
#include <stdexcept>
#include <vector>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include "graph_types.h"
#include "guaranteed.h"
#include "dag_potential.h"
#include "radix_heap.h"
#include "tree_repair.h"
#include "scc_correction.h"
#if !defined(DISABLE_ZERO_QUOTIENT) && !defined(FORCE_GUARANTEED)
#define ZERO_QUOTIENT_FILTER
#endif
#if !defined(DISABLE_FEEDBACK_PORTALS) && !defined(FORCE_GUARANTEED)
#define FEEDBACK_PORTAL_ACQUIRE
#endif
#include "feedback.h"
#include "full_scc.h"
#include "ordered.h"
#include "chain.h"
#include "fanout.h"
#include "zeroquotient.h"
#include "elimination.h"

static constexpr Cost INF=std::numeric_limits<Cost>::max();

// n,m <= INT32_MAX; arc lengths are signed32. A zero-filled anonymous page
// after the mapped file supplies a safe numeric/whitespace EOF sentinel,
// including when the input ends at an exact page boundary. The file mapping
// only replaces our own reserved pages. Outer line scans retain end checks.
struct Input {
 int fd; size_t size,mapped; const char *data,*p,*end;
 explicit Input(const char*name){
  fd=open(name,O_RDONLY);if(fd<0)throw std::runtime_error("cannot open input");
  struct stat st;if(fstat(fd,&st))throw std::runtime_error("cannot stat input");
  size=static_cast<size_t>(st.st_size);
  const long page_size=sysconf(_SC_PAGESIZE);
  if(page_size<=0)throw std::runtime_error("cannot get page size");
  const size_t page=static_cast<size_t>(page_size);
  const size_t rounded=(size+page-1)/page*page;mapped=rounded+page;
  data=static_cast<const char*>(mmap(nullptr,mapped,PROT_READ,MAP_PRIVATE|MAP_ANONYMOUS,-1,0));
  if(data==MAP_FAILED)throw std::runtime_error("cannot reserve input");
  if(size && mmap(const_cast<char*>(data),rounded,PROT_READ,MAP_PRIVATE|MAP_FIXED,fd,0)==MAP_FAILED)
   throw std::runtime_error("cannot map input");
  p=data;end=data+size;
 }
 ~Input(){munmap(const_cast<char*>(data),mapped);close(fd);}
 void space(){while(*p==' ' || *p=='\t' || *p=='\r')++p;}
 int64_t integer(){
  space();bool negative=*p=='-';
  if(*p=='-' || *p=='+')++p;
  unsigned digit=unsigned(static_cast<unsigned char>(*p)-'0');
  if(digit>9)throw std::runtime_error("missing integer");
  uint64_t x=0;
  do{x=x*10+digit;++p;digit=unsigned(static_cast<unsigned char>(*p)-'0');}while(digit<=9);
  if(x>2147483648ULL)throw std::runtime_error("integer outside input domain");
  return negative?-int64_t(x):int64_t(x);
 }
 void line_end(){while(p<end && *p!='\n')++p;if(p<end)++p;}
};
struct Arc{Vertex to;int32_t w;};
struct Raw{Vertex from,to;int32_t w;};

// Optional canonical-arc fast path. The 32-byte load is safe because Input
// reserves a zero-filled page after the mapped text. All unrecognized forms
// stay on the complete scalar DIMACS parser.
__attribute__((target("avx2"),always_inline))
static inline bool arc_tokens(const char* p,const char*&next,Raw& e){
 __m256i bytes=_mm256_loadu_si256(reinterpret_cast<const __m256i*>(p));
 __m256i digits=_mm256_sub_epi8(bytes,_mm256_set1_epi8('0'));
 __m256i valid=_mm256_cmpeq_epi8(_mm256_min_epu8(digits,_mm256_set1_epi8(9)),digits);
 uint32_t mask=uint32_t(_mm256_movemask_epi8(valid));
 uint32_t beginnings=mask&~(mask<<1);
 if(!beginnings)return false;
 unsigned a=__builtin_ctz(beginnings);beginnings&=beginnings-1;
 if(!beginnings)return false;
 unsigned b=__builtin_ctz(beginnings);beginnings&=beginnings-1;
 if(!beginnings)return false;
 unsigned c=__builtin_ctz(beginnings);
 // In the common path all three nonempty fields and their last delimiter
 // fit this block; full-width numbers and long whitespace go scalar.
 // Three distinct runs prove the first two complements nonzero; c>0
 // makes the third nonzero as well. Every ctz input is nonzero.
 unsigned na=__builtin_ctz(~(mask>>a));
 unsigned nb=__builtin_ctz(~(mask>>b));
 unsigned nc=__builtin_ctz(~(mask>>c));
 if(na>8 || nb>8 || nc>8 || c+nc>=32)return false;
 // Exactly one ordinary space between fields is optional fast-path form.
 bool neg=c && p[c-1]=='-';
 if(a!=1 || p[0]!=' ' || b!=a+na+1 || p[a+na]!=' ' ||
    c!=b+nb+1+unsigned(neg) || p[b+nb]!=' ')return false;
 auto parse=[](const char* s,unsigned len) __attribute__((target("avx2"))){
  alignas(16) static constexpr uint8_t shuffle[9][16]={
   {128,128,128,128,128,128,128,128,128,128,128,128,128,128,128,128},
   {128,128,128,128,128,128,128,0,128,128,128,128,128,128,128,128},
   {128,128,128,128,128,128,0,1,128,128,128,128,128,128,128,128},
   {128,128,128,128,128,0,1,2,128,128,128,128,128,128,128,128},
   {128,128,128,128,0,1,2,3,128,128,128,128,128,128,128,128},
   {128,128,128,0,1,2,3,4,128,128,128,128,128,128,128,128},
   {128,128,0,1,2,3,4,5,128,128,128,128,128,128,128,128},
   {128,0,1,2,3,4,5,6,128,128,128,128,128,128,128,128},
   {0,1,2,3,4,5,6,7,128,128,128,128,128,128,128,128}};
  __m128i d=_mm_sub_epi8(_mm_loadu_si128(reinterpret_cast<const __m128i*>(s)),_mm_set1_epi8('0'));
  d=_mm_shuffle_epi8(d,_mm_load_si128(reinterpret_cast<const __m128i*>(shuffle[len])));
  __m128i pair=_mm_maddubs_epi16(d,_mm_set1_epi16(0x010a));
  __m128i quad=_mm_madd_epi16(pair,_mm_set1_epi32(0x00010064));
  return uint32_t(_mm_cvtsi128_si32(quad))*10000+uint32_t(_mm_extract_epi32(quad,1));
 };
 uint32_t u=parse(p+a,na),v=parse(p+b,nb),w=parse(p+c,nc);
 if(!u || !v)return false;
 e={u-1,v-1,neg?-int32_t(w):int32_t(w)};next=p+c+nc;return true;
}

// A second, format-general attempt. All speculative reads fit Input's guard
// page; on every failure e and next stay untouched and scalar parsing restarts.
__attribute__((target("avx2"),always_inline))
static inline bool arc_tokens_general(const char* p,const char*&next,Raw& e){
 __m256i bytes=_mm256_loadu_si256(reinterpret_cast<const __m256i*>(p));
 __m256i digits=_mm256_sub_epi8(bytes,_mm256_set1_epi8('0'));
 __m256i valid=_mm256_cmpeq_epi8(_mm256_min_epu8(digits,_mm256_set1_epi8(9)),digits);
 uint32_t mask=uint32_t(_mm256_movemask_epi8(valid));
 uint32_t beginnings=mask&~(mask<<1);
 if(!beginnings)return false;
 unsigned a=__builtin_ctz(beginnings);beginnings&=beginnings-1;
 if(!beginnings)return false;
 unsigned b=__builtin_ctz(beginnings);beginnings&=beginnings-1;
 if(!beginnings)return false;
 unsigned c=__builtin_ctz(beginnings);
 // a<b<c, so each shifted digit mask has a zero in its unsigned 32-bit
 // complement, including when its byte run reaches the last vector byte.
 unsigned na=__builtin_ctz(~(mask>>a));
 unsigned nb=__builtin_ctz(~(mask>>b));
 unsigned nc=__builtin_ctz(~(mask>>c));
 if(na>10 || nb>10 || nc>10 || c+nc>=32)return false;
 __m256i horizontal=_mm256_or_si256(_mm256_cmpeq_epi8(bytes,_mm256_set1_epi8(' ')),
   _mm256_or_si256(_mm256_cmpeq_epi8(bytes,_mm256_set1_epi8('\t')),
                   _mm256_cmpeq_epi8(bytes,_mm256_set1_epi8('\r'))));
 uint32_t white=uint32_t(_mm256_movemask_epi8(horizontal));
 uint32_t minus=uint32_t(_mm256_movemask_epi8(_mm256_cmpeq_epi8(bytes,_mm256_set1_epi8('-'))));
 uint32_t plus=uint32_t(_mm256_movemask_epi8(_mm256_cmpeq_epi8(bytes,_mm256_set1_epi8('+'))));
 uint32_t sign=minus|plus,allowed_sign=0;
 if(a && (sign&(uint32_t(1)<<(a-1))))allowed_sign|=uint32_t(1)<<(a-1);
 if(sign&(uint32_t(1)<<(b-1)))allowed_sign|=uint32_t(1)<<(b-1);
 if(sign&(uint32_t(1)<<(c-1)))allowed_sign|=uint32_t(1)<<(c-1);
 uint32_t prefix=(uint32_t(1)<<(c+nc))-1;
 if((prefix&~(mask|white|allowed_sign)) || (minus&allowed_sign&~(uint32_t(1)<<(c-1))))return false;
 auto parse=[](const char* s,unsigned len) __attribute__((target("avx2"))){
  // Twelve decimal positions make three four-digit groups. The first
  // group has at most two actual digits; the exact result fits uint64.
  alignas(16) static constexpr uint8_t shuffle[11][16]={
   {128,128,128,128,128,128,128,128,128,128,128,128,128,128,128,128},
   {128,128,128,128,128,128,128,128,128,128,128,0,128,128,128,128},
   {128,128,128,128,128,128,128,128,128,128,0,1,128,128,128,128},
   {128,128,128,128,128,128,128,128,128,0,1,2,128,128,128,128},
   {128,128,128,128,128,128,128,128,0,1,2,3,128,128,128,128},
   {128,128,128,128,128,128,128,0,1,2,3,4,128,128,128,128},
   {128,128,128,128,128,128,0,1,2,3,4,5,128,128,128,128},
   {128,128,128,128,128,0,1,2,3,4,5,6,128,128,128,128},
   {128,128,128,128,0,1,2,3,4,5,6,7,128,128,128,128},
   {128,128,128,0,1,2,3,4,5,6,7,8,128,128,128,128},
   {128,128,0,1,2,3,4,5,6,7,8,9,128,128,128,128}};
  __m128i d=_mm_sub_epi8(_mm_loadu_si128(reinterpret_cast<const __m128i*>(s)),_mm_set1_epi8('0'));
  d=_mm_shuffle_epi8(d,_mm_load_si128(reinterpret_cast<const __m128i*>(shuffle[len])));
  __m128i pair=_mm_maddubs_epi16(d,_mm_set1_epi16(0x010a));
  __m128i quad=_mm_madd_epi16(pair,_mm_set1_epi32(0x00010064));
  return uint64_t(uint32_t(_mm_cvtsi128_si32(quad)))*100000000+
   uint64_t(uint32_t(_mm_extract_epi32(quad,1)))*10000+uint32_t(_mm_extract_epi32(quad,2));
 };
 uint64_t u=parse(p+a,na),v=parse(p+b,nb),w=parse(p+c,nc);
 bool neg=(minus&(uint32_t(1)<<(c-1)))!=0;
 if(!u || !v || u>INT32_MAX || v>INT32_MAX || w>uint64_t(INT32_MAX)+unsigned(neg))return false;
 e={Vertex(u-1),Vertex(v-1),int32_t(neg?-int64_t(w):int64_t(w))};next=p+c+nc;return true;
}

// Trivial Arc objects are default-initialized, not zero-filled before every
// final CSR position is written. The public read-only range matches vector.
struct ArcStorage {
 std::unique_ptr<Arc[]> memory;
 size_t length=0;
 void resize(size_t amount){memory.reset(amount?new Arc[amount]:nullptr);length=amount;}
 size_t size()const{return length;}
 bool empty()const{return length==0;}
 Arc* data(){return memory.get();}
 const Arc* data()const{return memory.get();}
 Arc* begin(){return data();}
 const Arc* begin()const{return data();}
 Arc* end(){return length?data()+length:data();}
 const Arc* end()const{return length?data()+length:data();}
 Arc& operator[](size_t at){return memory[at];}
 const Arc& operator[](size_t at)const{return memory[at];}
};
struct Graph{
 Vertex n=0,source=0,declared_n=0;
 bool dense=true,has_negative=false;
 int monotone_direction=0;
 std::vector<Cost> early_distances;
 std::vector<Vertex>original,first;
 ArcStorage arcs;
 uint64_t label(Vertex v)const{return uint64_t(dense?v:original[v])+1;}
 __attribute__((target("avx2")))
 void read_simd(Input& in,std::vector<Raw>&raw)  {
   while(in.p<in.end){
    in.space();if(in.p==in.end)break;if(*in.p=='\n'){++in.p;continue;}
    char tag=*in.p++;
    if(tag=='p'){
     in.space();while(in.p<in.end && *in.p!=' ' && *in.p!='\t' && *in.p!='\n')++in.p;
     int64_t count=in.integer(),edges=in.integer();
     if(count<1 || count>INT32_MAX || edges<0 || edges>INT32_MAX)throw std::runtime_error("count outside input domain");
     declared_n=Vertex(count);raw.reserve(size_t(edges));
    }else if(tag=='n'){
     int64_t id=in.integer();if(id<1 || id>declared_n)throw std::runtime_error("source out of range");source=Vertex(id-1);
    }else if(tag=='a'){
     Raw e; const char* next;
     if(arc_tokens(in.p,next,e) || arc_tokens_general(in.p,next,e)){
      if(e.from>=declared_n || e.to>=declared_n)throw std::runtime_error("arc out of range");
      in.p=next;raw.push_back(e);has_negative|=e.w<0;
     }else{
      int64_t u=in.integer(),v=in.integer(),w=in.integer();
      if(u<1 || v<1 || u>declared_n || v>declared_n || w<INT32_MIN || w>INT32_MAX)throw std::runtime_error("arc out of range");
      raw.push_back({Vertex(u-1),Vertex(v-1),int32_t(w)});has_negative|=w<0;
     }
    }
    in.line_end();
   }
  }

 void read_scalar(Input& in,std::vector<Raw>&raw)  {
   while(in.p<in.end){
    in.space();if(in.p==in.end)break;if(*in.p=='\n'){++in.p;continue;}
    char tag=*in.p++;
    if(tag=='p'){
     in.space();while(in.p<in.end && *in.p!=' ' && *in.p!='\t' && *in.p!='\n')++in.p;
     int64_t count=in.integer(),edges=in.integer();
     if(count<1 || count>INT32_MAX || edges<0 || edges>INT32_MAX)throw std::runtime_error("count outside input domain");
     declared_n=Vertex(count);raw.reserve(size_t(edges));
    }else if(tag=='n'){
     int64_t id=in.integer();if(id<1 || id>declared_n)throw std::runtime_error("source out of range");source=Vertex(id-1);
    }else if(tag=='a'){
     int64_t u=in.integer(),v=in.integer(),w=in.integer();
     if(u<1 || v<1 || u>declared_n || v>declared_n || w<INT32_MIN || w>INT32_MAX)throw std::runtime_error("arc out of range");
     raw.push_back({Vertex(u-1),Vertex(v-1),int32_t(w)});has_negative|=w<0;
    }
    in.line_end();
   }
  }

 explicit Graph(const char*filename){
  std::vector<Raw>raw;
  {Input in(filename);if(__builtin_cpu_supports("avx2"))read_simd(in,raw);else read_scalar(in,raw);}
  if(!declared_n)throw std::runtime_error("missing graph header");
  // Keep sparse huge-count graphs small, including immediate cycle answers.
  dense=uint64_t(declared_n)<=std::max(uint64_t(65536),uint64_t(raw.size())*2+1);
  if(dense)n=declared_n;
  else{
   std::map<Vertex,Vertex>rank;rank.emplace(source,0);
   for(const Raw&e:raw){rank.emplace(e.from,0);rank.emplace(e.to,0);}
   original.reserve(rank.size());
   for(auto&[id,index]:rank){index=Vertex(original.size());original.push_back(id);}
   source=rank.find(source)->second;n=Vertex(original.size());
   for(Raw&e:raw){e.from=rank.find(e.from)->second;e.to=rank.find(e.to)->second;}
  }
#ifndef DISABLE_DAG_ORDER
  // Generic topological-order certificate over the stored vertex IDs.
  // A conflicting orientation rejects immediately, never guesses a setting.
  int direction=0;bool stream_order=true,seen_tail=false;Vertex previous_tail=0;
  for(const Raw&e:raw){
   if(e.from==e.to){if(e.w<0){direction=0;stream_order=false;break;}continue;}
   int next_direction=e.from<e.to?1:-1;
   if(direction && direction!=next_direction){direction=0;stream_order=false;break;}
   direction=next_direction;
   if(seen_tail && (direction>0?e.from<previous_tail:e.from>previous_tail))stream_order=false;
   previous_tail=e.from;seen_tail=true;
  }
  monotone_direction=direction;
#ifndef DISABLE_STREAMING_DAG
  if(stream_order){
   early_distances.assign(n,INF);early_distances[source]=0;
   // All non-self tails are in the certified topological order; every
   // incoming value is final before its tail is processed. Self arcs here
   // are nonnegative, so they cannot improve any label.
   for(const Raw&e:raw)if(e.from!=e.to && early_distances[e.from]!=INF){
    Cost candidate=early_distances[e.from]+Cost(e.w);
    if(candidate<early_distances[e.to])early_distances[e.to]=candidate;
   }
   return;
  }
#endif
#endif
  first.assign(size_t(n)+1,0);
  for(const Raw&e:raw)++first[e.from+1];
  for(Vertex u=0;u<n;++u)first[u+1]+=first[u];
  arcs.resize(raw.size());auto cursor=first;
  for(const Raw&e:raw)arcs[cursor[e.from]++]={e.to,e.w};
 }
};
struct Output{
 FILE*f;char buf[1<<16],inf_block[1<<16];size_t used=0;
 explicit Output(const char*name):f(fopen(name,"wb")){
  if(!f)throw std::runtime_error("cannot open output");
  for(size_t i=0;i<sizeof(inf_block);i+=4)memcpy(inf_block+i,"inf\n",4);
 }
 ~Output(){flush();fclose(f);}
 void flush(){if(used)fwrite(buf,1,used,f);used=0;}
 void word(const char*s){while(*s){if(used==sizeof(buf))flush();buf[used++]=*s++;}}
 void integer(Cost x){
  char t[32];size_t k=0;uint64_t y;
  if(x<0){word("-");y=uint64_t(-(x+1))+1;}else y=uint64_t(x);
  do{t[k++]=char('0'+y%10);y/=10;}while(y);
  if(used+k+1>=sizeof(buf))flush();
  while(k)buf[used++]=t[--k];
  buf[used++]='\n';
 }
 void infinities(uint64_t count){
  if(count<=sizeof(buf)/4){while(count){word("inf\n");--count;}return;}
  flush();while(count){size_t amount=size_t(std::min<uint64_t>(count,sizeof(inf_block)/4));fwrite(inf_block,4,amount,f);count-=amount;}
 }
 void distances(const Graph&g,const std::vector<Cost>&d){
  word("distances\n");
  if(g.dense){for(Cost x:d)if(x==INF)word("inf\n");else integer(x);return;}
  uint64_t previous=0;
  for(Vertex u=0;u<g.n;++u){uint64_t id=uint64_t(g.original[u])+1;infinities(id-previous-1);if(d[u]==INF)word("inf\n");else integer(d[u]);previous=id;}
  infinities(uint64_t(g.declared_n)-previous);
 }
 void cycle(const Graph&g,const std::vector<Vertex>&c){word("negative-cycle\n");for(Vertex u:c)integer(Cost(g.label(u)));}
};

// Heap indices and positions fit uint32, with an unsigned sentinel. Child
// multiplication is performed only after proving the child is in range.
template<class Distance>class MinHeap{
    const std::vector<Distance>&key;
    std::vector<Vertex>heap,position;
    bool less(Vertex a,Vertex b)const{return key[a]<key[b] || (key[a]==key[b] && a<b);}
public:
    explicit MinHeap(const std::vector<Distance>&d):key(d),position(d.size(),NO_VERTEX){heap.reserve(d.size());}
    bool empty()const{return heap.empty();}
    void update(Vertex v){
        Vertex at=position[v];if(at==NO_VERTEX){at=heap.size();heap.push_back(v);}
        while(at){Vertex parent=(at-1)/4;if(!less(v,heap[parent]))break;heap[at]=heap[parent];position[heap[at]]=at;at=parent;}
        heap[at]=v;position[v]=at;
    }
    Vertex pop(){
        Vertex root=heap[0],last=heap.back();heap.pop_back();position[root]=NO_VERTEX;
        if(heap.empty())return root;
        Vertex at=0,count=heap.size();
        while(count>1 && at<=(count-2)/4){
            Vertex first=4*at+1,best=first,stop=first+std::min(Vertex(4),count-first);
            for(Vertex c=first+1;c<stop;++c)if(less(heap[c],heap[best]))best=c;
            if(!less(heap[best],last))break;
            heap[at]=heap[best];position[heap[at]]=at;at=best;
        }
        heap[at]=last;position[last]=at;return root;
    }
};

// All predecessor arcs are real, reachable arcs. Only return an explicitly
// verified simple negative cycle; counters alone never certify a cycle.
static std::vector<Vertex> predecessor_cycle(const std::vector<Vertex> &pred,
                                         const std::vector<int32_t> &pw,
                                         const std::vector<Vertex> &vertices) {
    std::vector<uint8_t> color(pred.size(),0);
    std::vector<Vertex> path;
    for (Vertex root : vertices) {
        if (color[root]) continue;
        Vertex v=root; path.clear();
        while (v!=NO_VERTEX && color[v]==0) { color[v]=1; path.push_back(v); v=pred[v]; }
        if (v!=NO_VERTEX && color[v]==1) {
            std::vector<Vertex> cycle;
            __int128 sum=0;
            Vertex u=v;
            do { cycle.push_back(u); sum+=pw[u]; u=pred[u]; } while (u!=v);
            if (sum<0) { std::reverse(cycle.begin(),cycle.end()); return cycle; }
        }
        for (Vertex u:path) color[u]=2;
    }
    return {};
}

// All keys are monotone unsigned integers. Duplicate entries are discarded
// before scanning arcs. Each push is redistributed at most 64 times.
static void dijkstra(const Graph &g,std::vector<Cost>&d){
 d.assign(g.n,INF);d[g.source]=0;
#ifdef FOURHEAP_DIJKSTRA
 MinHeap<Cost>heap(d);heap.update(g.source);
#else
 negsssp_radix::LazyHeap64<Vertex>heap;heap.push(0,g.source);
#endif
 while(!heap.empty()){
#ifdef FOURHEAP_DIJKSTRA
  Vertex u=heap.pop();
#else
  auto entry=heap.pop();Vertex u=entry.value;
  if(entry.key!=uint64_t(d[u]))continue;
#endif
  Cost du=d[u];
  for(Vertex j=g.first[u];j<g.first[u+1];++j){
   const Arc&e=g.arcs[j];Cost nd=du+e.w;
   if(nd<d[e.to]){d[e.to]=nd;
#ifdef FOURHEAP_DIJKSTRA
    heap.update(e.to);
#else
    heap.push(uint64_t(nd),e.to);
#endif
   }
  }
 }
}
// Feasible all-source potentials make d-phi monotone and nonnegative. Paths
// and all-source labels have magnitude <n*2^31<2^62, so keys fit uint64/int64.
static void potential_dijkstra(const Graph&g,const std::vector<Cost>&phi,std::vector<Cost>&d){
 d.assign(g.n,INF);d[g.source]=0;
#ifdef FOURHEAP_DIJKSTRA
 std::vector<Cost>key(g.n);key[g.source]=-phi[g.source];
 MinHeap<Cost>heap(key);heap.update(g.source);
#else
 negsssp_radix::LazyHeap64<Vertex>heap;heap.push(uint64_t(-phi[g.source]),g.source);
#endif
 while(!heap.empty()){
#ifdef FOURHEAP_DIJKSTRA
  Vertex u=heap.pop();
#else
  auto entry=heap.pop();Vertex u=entry.value;
  if(entry.key!=uint64_t(d[u]-phi[u]))continue;
#endif
  Cost du=d[u];
  for(Vertex j=g.first[u];j<g.first[u+1];++j){
   const Arc&e=g.arcs[j];Cost nd=du+e.w;
   if(nd<d[e.to]){d[e.to]=nd;
#ifdef FOURHEAP_DIJKSTRA
    key[e.to]=nd-phi[e.to];heap.update(e.to);
#else
    heap.push(uint64_t(nd-phi[e.to]),e.to);
#endif
   }
  }
 }
}

// A small-label-first label-correcting pass, strictly bounded by edge work.
// Walks are capped by charged work; a guard also protects the INF sentinel.
static bool bounded_queue(const Graph &g, const std::vector<Vertex> &vertices,
                          size_t reachable_edges, std::vector<Cost> &d,
                          std::vector<Vertex> &cycle) {
    const Work limit = 32*(Work(reachable_edges)+vertices.size()+1);
    const Work check_stride=Work(reachable_edges)+vertices.size()+1;
    Work work=0, next_check=check_stride;
    std::vector<Vertex> pred(g.n,NO_VERTEX), q(vertices.size()+1);
    std::vector<int32_t> pw(g.n,0);
    std::vector<uint8_t> inq(g.n,0);
    size_t head=0,tail=0,cap=q.size();
    auto push_back=[&](Vertex v) { q[tail]=v; if(++tail==cap)tail=0;inq[v]=1; };
    auto push_front=[&](Vertex v) { if(head==0)head=cap; q[--head]=v;inq[v]=1; };
    d.assign(g.n,INF); d[g.source]=0; push_back(g.source);
    while(head!=tail) {
        Vertex u=q[head];if(++head==cap)head=0;inq[u]=0;
        ++work;
        Cost du=d[u];
        for(size_t j=g.first[u];j<g.first[u+1];++j) {
            if(++work>limit) return false;
            const Arc &e=g.arcs[j];
            __int128 candidate=__int128(du)+e.w;
            if(candidate<-INF || candidate>=INF) return false;
            Cost nd=static_cast<Cost>(candidate);
            if(nd<d[e.to]) {
                d[e.to]=nd;pred[e.to]=u;pw[e.to]=e.w;
                if(!inq[e.to]) {
                    if(head!=tail && nd<d[q[head]]) push_front(e.to);
                    else push_back(e.to);
                }
            }
        }
        if(work>=next_check) {
            cycle=predecessor_cycle(pred,pw,vertices);
            if(!cycle.empty()) return true;
            next_check=work+check_stride;
        }
    }
    return true;
}

// Goldberg--Radzik style admissible-graph sweeps. Labels stay fixed during
// DFS, then arcs are relaxed in reverse finish order. Zero-cost admissible
// cycles are harmless; a DFS back edge with a strict finite inequality
// certifies a negative cycle, whose weight we also check explicitly.
// This is only a heuristic fast path: every loop consumes a linear work cap.
static bool bounded_topological(const Graph &g,const std::vector<Vertex> &vertices,
                                size_t reachable_edges,std::vector<Cost> &d,
                                std::vector<Vertex> &cycle,bool warm_labels=false) {
    cycle.clear();
    // m,n<=INT32_MAX => limit<2^38; work is tested after every increment.
    const uint64_t limit=64*(uint64_t(reachable_edges)+vertices.size()+1);
    uint64_t work=0;
    auto walk_sum=[](Cost path,int32_t weight,Cost&sum){
        // Failed arithmetic abandons only this optional method. Preserve
        // the old finite range [-INT64_MAX,INT64_MAX), excluding sentinels.
        return !__builtin_add_overflow(path,Cost(weight),&sum) && sum>=-INF && sum<INF;
    };
    std::vector<uint8_t> state(g.n,0); // idle, active, DFS, finished
    std::vector<size_t> current(g.n);
    std::vector<Vertex> parent(g.n,NO_VERTEX),strict_depth(g.n,0),active,stack,finished;
    std::vector<int32_t> parent_weight(g.n);
    active.reserve(vertices.size());stack.reserve(vertices.size());finished.reserve(vertices.size());
    if(warm_labels){
        // Ordered correction left only attained source-walk upper bounds.
        // Infinity is allowed; schedule every reached tail for certification.
        for(Vertex u:vertices){active.push_back(u);state[u]=1;}
    }else{
        d.assign(g.n,INF);d[g.source]=0;active.push_back(g.source);state[g.source]=1;
    }
    while(!active.empty()) {
        if(++work>limit)return false;
        finished.clear();
        while(!active.empty()) {
            if(++work>limit)return false;
            Vertex root=active.back();active.pop_back();
            if(state[root]!=1)continue;
            bool violated=false;
            for(size_t j=g.first[root];j<g.first[root+1];++j) {
                if(++work>limit)return false;
                const Arc &e=g.arcs[j];
                if(d[root]!=INF){
                    Cost candidate;
                    if(!walk_sum(d[root],e.w,candidate))return false;
                    if(candidate<d[e.to]){violated=true;break;}
                }
            }
            if(!violated) { state[root]=0;continue; }
            state[root]=2;current[root]=g.first[root];strict_depth[root]=0;parent[root]=NO_VERTEX;
            stack.push_back(root);
            while(!stack.empty()) {
                if(++work>limit)return false;
                Vertex u=stack.back();
                if(current[u]==g.first[u+1]) {
                    stack.pop_back();state[u]=3;finished.push_back(u);continue;
                }
                const Arc &e=g.arcs[current[u]++];
                bool finite=d[u]!=INF;
                Cost nd=INF;
                if(finite && !walk_sum(d[u],e.w,nd))return false;
                if(nd>d[e.to])continue;
                if(state[e.to]<2) {
                    state[e.to]=2;current[e.to]=g.first[e.to];parent[e.to]=u;parent_weight[e.to]=e.w;
                    strict_depth[e.to]=strict_depth[u]+(finite && nd<d[e.to]);
                    stack.push_back(e.to);
                } else if(state[e.to]==2 && finite && d[e.to]!=INF &&
                          (strict_depth[u]>strict_depth[e.to] || nd<d[e.to])) {
                    __int128 total=e.w;std::vector<Vertex> candidate_cycle;Vertex v=u;
                    while(v!=e.to) {
                        if(++work>limit)return false;
                        candidate_cycle.push_back(v);total+=parent_weight[v];v=parent[v];
                    }
                    candidate_cycle.push_back(v);
                    if(total<0) {
                        std::reverse(candidate_cycle.begin(),candidate_cycle.end());
                        cycle.swap(candidate_cycle);return true;
                    }
                }
            }
        }
        for(size_t k=finished.size();k>0;--k) {
            if(++work>limit)return false;
            Vertex u=finished[k-1];state[u]=0;
            if(d[u]==INF)continue;
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                if(++work>limit)return false;
                const Arc &e=g.arcs[j];Cost nd;
                if(!walk_sum(d[u],e.w,nd))return false;
                if(nd<d[e.to]) {
                    d[e.to]=Cost(nd);
                    if(state[e.to]==0) { state[e.to]=1;active.push_back(e.to); }
                }
            }
        }
    }
    // A deterministic certificate protects the less usual admissible sweeps.
    if(d[g.source]!=0)return false;
    for(Vertex u:vertices) {
        if(d[u]==INF)return false;
        for(size_t j=g.first[u];j<g.first[u+1];++j)
            if(__int128(d[u])+g.arcs[j].w<d[g.arcs[j].to])return false;
    }
    return true;
}

int main(int argc,char **argv) {
    try {
        if(argc!=3) return 2;
        Graph g(argv[1]);
        Output output(argv[2]);
        std::vector<Cost> d;
        if(!g.early_distances.empty()){output.distances(g,g.early_distances);return 0;}
        if(g.monotone_direction){
            d.assign(g.n,INF);d[g.source]=0;
            for(Vertex at=0;at<g.n;++at){
                Vertex u=g.monotone_direction>0?at:g.n-1-at;
                if(d[u]==INF)continue;
                for(Vertex j=g.first[u];j<g.first[u+1];++j){
                    const Arc&e=g.arcs[j];Cost candidate=d[u]+Cost(e.w);
                    if(candidate<d[e.to])d[e.to]=candidate;
                }
            }
            output.distances(g,d);return 0;
        }
        if(!g.has_negative) { dijkstra(g,d);output.distances(g,d);return 0; }

        // One complete source DFS also supplies the full SCC decomposition.
        // The retained discovery order preserves real simple tree seeds.
        FullSCCData decomposition=decompose_full_scc(g,d);
        const auto& reachable=decomposition.reachable;
        const size_t reachable_edges=decomposition.reachable_edges;
        if(decomposition.negative_selfloop!=NO_VERTEX) {
            output.cycle(g,{decomposition.negative_selfloop});return 0;
        }
        if(!decomposition.reachable_negative) {dijkstra(g,d);output.distances(g,d);return 0;}
        if(decomposition.components==reachable.size()) {
            // Singleton SCCs form a DAG after ignoring nonnegative selfloops.
            // Path-based DFS emitted SCCs sink first; reverse members is topological.
            for(size_t at=decomposition.members.size();at>0;--at) {
                Vertex u=decomposition.members[at-1];
                for(Vertex j=g.first[u];j<g.first[u+1];++j) {
                    const Arc&e=g.arcs[j];Cost nd=d[u]+e.w;
                    if(nd<d[e.to])d[e.to]=nd;
                }
            }
            output.distances(g,d);return 0;
        }
        std::vector<Vertex> cycle;
#ifndef FORCE_GUARANTEED
#ifndef DISABLE_FEEDBACK_PORTALS
        if(bounded_feedback_portals(g,reachable,reachable_edges,decomposition.feedback,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
        decomposition.feedback={};
#endif
#ifndef DISABLE_ZERO_QUOTIENT
        // Seeds are still the fixed simple discovery-tree labels here. A
        // failed exact quotient preserves them (answer aliases h) and cycle.
        if(decomposition.zero_return &&
           bounded_zero_quotient(g,reachable,reachable_edges,d,d,cycle,nullptr,
                                 &decomposition.zero_partition)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
        // No later stage uses the prepared zero SCCs. Release them on a miss.
        decomposition.zero_partition={};
#endif
#ifndef DISABLE_FANOUT
        if(bounded_fanout(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
#ifndef DISABLE_CHAIN
        if(bounded_chain(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
        std::vector<Cost> dag_phi;
#ifndef DISABLE_DAG_POTENTIAL
        if(certified_dag_potential(g,reachable,dag_phi,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);
            else { potential_dijkstra(g,dag_phi,d);output.distances(g,d); }
            return 0;
        }
#endif
#ifndef DISABLE_FULL_SCC
        if(certified_full_scc<true>(g,decomposition,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
        bool warm_labels=false;
#ifndef DISABLE_ORDERED
        if(bounded_ordered<4,true,false,false>(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
        warm_labels=true;
#endif
#ifndef DISABLE_TOPOLOGICAL
        if(bounded_topological(g,reachable,reachable_edges,d,cycle,warm_labels)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
#ifndef DISABLE_ELIMINATION
        // Bounded-fill rescue is deliberately late: old fast paths pay no
        // acquisition cost. A miss preserves the current labels and cycle.
        if(bounded_elimination(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
#ifndef DISABLE_TREE_REPAIR
        // Recreate simple source-path upper bounds after failed sweeps.
        // Reachability discovery order puts each original parent before its
        // child, independently of the emitted component order.
        d.assign(g.n,INF);d[g.source]=0;
        for(Vertex u:reachable){
            for(size_t j=g.first[u];j<g.first[u+1];++j){
                const Arc&e=g.arcs[j];
                if(d[e.to]==INF)d[e.to]=d[u]+e.w;
            }
        }
        if(bounded_tree_repair(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
#ifndef FORCE_TOPOLOGICAL
        if(bounded_queue(g,reachable,reachable_edges,d,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);else output.distances(g,d);
            return 0;
        }
#endif
#ifndef DISABLE_SCC_CORRECTION
        // Expensive structural rescue only after both bounded relaxations
        // fail: it contracts nonpositive reduced SCCs, fixes their DAG and
        // certifies every original inequality, or returns a verified cycle.
        if(certified_scc_correction(g,reachable,dag_phi,cycle)) {
            if(!cycle.empty())output.cycle(g,cycle);
            else {potential_dijkstra(g,dag_phi,d);output.distances(g,d);}
            return 0;
        }
#endif
#endif
        // The heuristic did not finish. Discard its labels and use the
        // guaranteed Las Vegas scaling/decomposition algorithm.
        std::vector<Vertex> local(g.n,NO_VERTEX);
        for(size_t i=0;i<reachable.size();++i)local[reachable[i]]=i;
        guaranteed::Graph h;
        h.n=reachable.size();h.edges.reserve(reachable_edges);
        for(Vertex u:reachable) {
            // Comparison keys are vertex IDs: O(log n), independent of m.
            // Only shortest parallel arcs can affect distances or cycles.
            std::map<Vertex,int32_t> minimum;
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];auto [it,inserted]=minimum.emplace(local[e.to],e.w);
                if(!inserted && e.w<it->second)it->second=e.w;
            }
            for(auto [v,w]:minimum)h.edges.push_back({local[u],v,w});
        }
        auto phi=guaranteed::feasible_potential_or_cycle(h,cycle);
        if(!cycle.empty()) {
            for(Vertex &u:cycle)u=reachable[u];
            output.cycle(g,cycle);return 0;
        }
        using Wide = guaranteed::Weight;
        std::vector<Wide> dist(reachable.size());
        MinHeap<Wide> heap(dist);
        std::vector<uint8_t> finite(reachable.size(),0);
        Vertex source=local[g.source];finite[source]=1;dist[source]=0;heap.update(source);
        while(!heap.empty()) {
            Vertex lu=heap.pop();Wide du=dist[lu];
            Vertex u=reachable[lu];
            for(size_t j=g.first[u];j<g.first[u+1];++j) {
                const Arc &e=g.arcs[j];Vertex v=local[e.to];
                Wide nd=du+Wide(e.w)+phi[lu]-phi[v];
                if(!finite[v] || nd<dist[v]) { finite[v]=1;dist[v]=nd;heap.update(v); }
            }
        }
        d.assign(g.n,INF);
        for(size_t i=0;i<reachable.size();++i)d[reachable[i]]=(dist[i]-phi[source]+phi[i]).convert_to<Cost>();
        output.distances(g,d);
        return 0;
    } catch(const std::exception &e) { fprintf(stderr,"solver: %s\n",e.what());return 1; }
}

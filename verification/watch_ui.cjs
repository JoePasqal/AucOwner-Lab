const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const elements = new Map(), calls = [];
class Element {
  constructor() {
    this.events = {};
    this.writes = 0;
    this.value = '';
    this.classList = {toggle(){}};
  }
  set innerHTML(value){this.writes++;this.html=value;}
  get innerHTML(){return this.html;}
  addEventListener(type, fn){this.events[type]=fn;}
  querySelectorAll(){return [];}
}
const dom = id => {
  if(!elements.has(id))elements.set(id,new Element());
  return elements.get(id);
};
const context = vm.createContext({
  $: dom,
  state: {region:'RU', groups:[]},
  esc: v=>String(v).replaceAll('"','&quot;'),
  wholeInput: String, money: String, dec: String, when: String,
  itemName: item=>item.name,
  renderStackPrices: ()=>'',
  table: (headers,rows)=>rows.map(x=>x.join('|')).join('\n'),
  openAnalysis: (id,options)=>calls.push([id, {...options}]),
});
vm.runInContext(fs.readFileSync('files/web/watch.js','utf8'),context);
const item={id:'qatest1',name:'Новый предмет'};
const end=new Date(Date.now()+3600000).toISOString();
const lot={unit_price:10,total_price:10,amount:1,end,fingerprint:'a'};
const expired={...lot,end:'2001-01-01T00:00:00Z'};
const watch={rules:[{key:'EU-qatest1',region:'EU',item,matches:[lot,lot,expired]}],
  alerts:[{region:'NA',item:{id:'qatest2',name:'Из сигнала'},lot}]};
context.watch=watch;
vm.runInContext('setupWatch();renderWatch(watch);renderWatch(watch);',context);
const card = dom('watch-rules').innerHTML;
assert.match(card, /type="button"[^>]+data-watch-analysis="qatest1" data-watch-region="EU"/);
const hits=dom('watch-hits-EU-qatest1');
assert.equal((hits.innerHTML.match(/data-watch-analysis="qatest1"/g)||[]).length,2);
assert.equal(hits.writes,1);
assert.match(dom('watch-alerts').innerHTML, /data-watch-analysis="qatest2" data-watch-region="NA"/);
(async()=>{
  const handler=dom('watch-panel').events.click;
  for(const [watchAnalysis,watchRegion] of [['qatest1','EU'],['qatest2','NA']]) {
    await handler({target:{closest(selector){assert.equal(selector,'[data-watch-analysis]');return {dataset:{watchAnalysis,watchRegion}};}}});
  }
  await handler({target:{closest:()=>null}});
  assert.deepEqual(calls,[['qatest1',{region:'EU',from_watch:true}],['qatest2',{region:'NA',from_watch:true}]]);
  console.log('Watch card, matching rows, signal, stable rendering and click routing: OK');
})().catch(e=>{console.error(e);process.exitCode=1;});

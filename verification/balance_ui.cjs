const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(){
    this.value='';this.hidden=false;this.events={};this.style={};
    this.selectedOptions=[{textContent:'Чистая прибыль'}];
    this.classList={toggle(){}};
  }
  addEventListener(type,handler){this.events[type]=handler;}
  querySelectorAll(){return [];}
  querySelector(){return this;}
}
const nodes=new Map();
const $=id=>{
  if(!nodes.has(id))nodes.set(id,new Element());
  return nodes.get(id);
};
const state={region:'RU',trades:null}, submissions=[], toasts=[];
const wholeNumber=value=>Math.sign(value)*Math.round(Math.abs(value))||0;
const money=value=>wholeNumber(value).toLocaleString('ru-RU')+' ₽';
const context=vm.createContext({
  $, state, wholeNumber, money, esc:String, dec:String,
  itemName:item=>item.name,
  api:async (path,payload)=>{submissions.push([path,{...payload}]);},
  poll:async()=>{}, toast:msg=>toasts.push(msg),
  localStorage:{getItem:()=>null,setItem(){}},
});
for(const file of ['history-ui','journal-stats','trades']){
  vm.runInContext(fs.readFileSync('files/web/'+file+'.js','utf8'),context);
}
const dateAtDaysAgo=days=>new Date(Date.now()-days*86400000-1000).toISOString();
const sold=(days,profit)=>({region:'RU',item:{id:'qatest3',name:'Предмет'},quantity:1,
  sold_at:dateAtDaysAgo(days),totals:{profit,gross_sale:500,spent:200,commission:10}});
const saved=state.trades={
  history:[sold(0,300),sold(8,200)],summary:{realized_profit:500,sold_count:2},
  capital:{RU:{balance:null,invested:500000,proceeds:705000,at_cost:null,potential:null},
    EU:{balance:50000,invested:80000,proceeds:100000,at_cost:130000,potential:150000}},
};
$('trade-profit-period').value='1';
$('trade-chart-metric').value='profit';
const render=()=>vm.runInContext('renderTradeProfit(state.trades)',context);
vm.runInContext('setupTrades()',context);
render();
assert.equal($('trade-period-profit').textContent,money(300));
assert.match($('trade-all-time-profit').textContent,/За всё время 500/);
assert.equal($('trade-capital-potential').textContent,'—');
assert.equal($('trade-capital-invested').textContent,money(500000));
$('trade-profit-period').value='all';
$('trade-profit-period').events.change();
assert.equal($('trade-period-profit').textContent,money(500));
$('trade-balance-input').value='1 000 000';
saved.capital.RU.invested=450000;
render();
assert.equal($('trade-balance-input').value,'1 000 000');

(async()=>{
  const submit=$('trade-balance-form').events.submit;
  const event={preventDefault(){}};
  await submit(event);
  assert.deepEqual(submissions[0],['/api/trade-balance',{region:'RU',balance:1000000}]);
  Object.assign(saved.capital.RU,{balance:1000000,at_cost:1450000,potential:1705000});
  render();
  assert.equal($('trade-capital-potential').textContent,money(1705000));
  $('trade-profit-period').value='custom';
  $('trade-profit-period').events.change();
  assert.equal($('trade-period-profit').textContent,'—');
  assert.equal($('trade-capital-potential').textContent,money(1705000));
  state.region='EU';
  render();
  assert.equal($('trade-balance-region').textContent,'EU');
  assert.equal($('trade-balance-input').value,(50000).toLocaleString('ru-RU'));
  assert.equal($('trade-capital-potential').textContent,money(150000));
  $('trade-balance-input').value='0';
  await submit(event);
  assert.deepEqual(submissions[1],['/api/trade-balance',{region:'EU',balance:0}]);
  $('trade-balance-input').value='';
  await submit(event);
  assert.deepEqual(submissions[2],['/api/trade-balance',{region:'EU',balance:null}]);
  $('trade-balance-input').value='1,5';
  await submit(event);
  assert.equal(submissions.length,3);
  assert.match(toasts.at(-1),/целую сумму/);
  console.log('History period and all-time profit, region switch, portfolio rendering, draft and form submit: OK');
})().catch(error=>{console.error(error);process.exitCode=1;});

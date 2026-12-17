'use strict';
for(const [value,label] of [['ha_assist','Home Assistant Assist 中文集成评测'],['ha_assist_bad_cases','已审核 HA Bad Case 回归']]){
  const option=node('option',label);option.value=value;$('eval-suite').append(option);
}
const haConsent=node('label',undefined,'checkbox hidden');
const haApproved=node('input');haApproved.type='checkbox';
haConsent.append(haApproved,document.createTextNode('确认本次测试计划：在独立 Home Assistant 中操作及复位书房灯、卧室灯软件实体。'));
$('run-eval').closest('section').append(haConsent);
const haNote=node('p','HA 文本对话评测；软件实体结果不代表实物效果。选择“真实模型”将调用本地 Qwen。','muted hidden');
$('run-eval').closest('section').append(haNote);
const previousSuiteChanged=$('eval-suite').onchange;
$('eval-suite').onchange=()=>{
  previousSuiteChanged?.();
  const ha=$('eval-suite').value.startsWith('ha_assist');
  haConsent.classList.toggle('hidden',!ha);haNote.classList.toggle('hidden',!ha);haApproved.checked=false;
  if(ha){
    if(![...$('eval-agent').options].some(o=>o.value==='ha_external')){const o=node('option','Home Assistant Assist（外部对象）');o.value='ha_external';$('eval-agent').append(o);}
    $('eval-agent').value='ha_external';$('eval-agent').disabled=true;$('eval-split').disabled=true;$('eval-split').value='all';$('eval-judge').disabled=true;$('eval-judge').checked=false;
  }else $('eval-agent').querySelector('option[value="ha_external"]')?.remove();
  $('eval-mode').options[0].textContent=ha?'内置 Assist 规则基线':'离线工具 / 流程';
  $('eval-mode').options[1].textContent=ha?'本地 Qwen 对话 Agent':'真实模型任务';
};
const previousRunEvaluation=$('run-eval').onclick;
$('run-eval').onclick=async()=>{
  if(!$('eval-suite').value.startsWith('ha_assist'))return previousRunEvaluation();
  try{
    if(!haApproved.checked)throw Error('请先确认本次独立测试环境的执行与复位计划');
    const e=await api('/evaluations',{method:'POST',body:{suite:$('eval-suite').value,mode:$('eval-mode').value==='model'?'model':'rule',approve:true}});
    haApproved.checked=false;await showEval(e.id);
  }catch(e){toast(e.message);}
};
const previousShowEval=showEval;
showEval=async function(id){
  await previousShowEval(id);
  const e=state.evals.find(r=>r.id===id);
  if(e?.origin!=='ha_assist')return;
  const area=$('eval-detail');
  const metrics=area.querySelector('.metric-row');metrics.replaceChildren();
  for(const [value,label] of [[e.total,'用例总数'],[e.judged??0,'有效业务判定'],[e.passed??0,'业务通过'],[e.accuracy==null?'—':(e.accuracy*100).toFixed(1)+'%','有效判定通过率']]){
    const metric=node('div',undefined,'metric');metric.append(node('strong',String(value)),node('small',label));metrics.append(metric);
  }
  area.append(node('p','通过率以 PASS + FAIL 为分母；证据不足、环境错误和不适用用例分别展示。','muted'));
  const categories={};for(const r of e.results||[]){const c=categories[r.category]??={};c[r.verdict]=(c[r.verdict]||0)+1;}
  const placeholder=area.querySelector('pre');
  if(placeholder?.textContent.trim()==='{}'){
    const table=node('table',undefined,'criteria-table');const head=node('tr');
    for(const title of ['分类','通过','失败','不适用','其他'])head.append(node('th',title));table.append(head);
    for(const [name,counts] of Object.entries(categories)){const row=node('tr');for(const value of [name,counts.PASS||0,counts.FAIL||0,counts.NOT_APPLICABLE||0,(counts.INCONCLUSIVE||0)+(counts.INFRA_ERROR||0)])row.append(node('td',String(value)));table.append(row);}
    placeholder.replaceWith(table);
  }
  [...area.querySelectorAll('details')].forEach((detail,i)=>{const r=e.results[i];if(r)detail.querySelector('summary').textContent=r.verdict+' · '+r.id+' · '+r.category;});
  area.append(node('h3','外部被测对象'),jsonView(e.target),node('h3','判定分布'),jsonView(e.verdict_counts||{}));
  if(e.status==='running')area.append(button('停止本次 HA 评测',async()=>{
    await api('/evaluations/'+e.id+'/cancel',{method:'POST'});await showEval(e.id);
  }));
  for(const result of e.results||[]){
    if(!['FAIL','INCONCLUSIVE'].includes(result.verdict))continue;
    area.append(button('记录 HA Bad Case：'+result.id,async()=>{
      await api('/ha-assist/bad-cases',{method:'POST',body:{report_id:e.id,case_id:result.id,note:result.id+'：'+result.verdict}});
      await refreshCases();toast('已保存候选 Bad Case，请核对断言后审核');
    }));
  }
};

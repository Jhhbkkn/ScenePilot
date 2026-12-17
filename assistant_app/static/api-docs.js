'use strict';
function textNode(tag,text){const e=document.createElement(tag);e.textContent=text;return e;}
function schemaCard(title,value){const card=document.createElement('details');card.className='card';card.append(textNode('summary',title),textNode('pre',JSON.stringify(value,null,2)));return card;}
async function loadSchema(){const response=await fetch('/openapi.json');if(!response.ok)throw Error('无法加载接口协议');const schema=await response.json();const paths=document.getElementById('api-paths');paths.replaceChildren();for(const [path,methods] of Object.entries(schema.paths))for(const [method,definition] of Object.entries(methods))paths.append(schemaCard(method.toUpperCase()+' '+path+' · '+(definition.summary||''),definition));const models=document.getElementById('api-models');for(const [name,value] of Object.entries(schema.components?.schemas||{}))models.append(schemaCard(name,value));}
loadSchema().catch(error=>{document.getElementById('api-paths').textContent=error.message;});

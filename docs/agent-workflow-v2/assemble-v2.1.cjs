const fs = require('node:fs');
const path = require('node:path');
const dir = __dirname;
const docs = path.dirname(dir);
let text = fs.readFileSync(path.join(docs, 'Agent工作流系统架构与前端设计方案-V2.0.md'), 'utf8');
const changes = [
  ['设计方案 V2.0', '设计方案 V2.1'],
  ['V2 将上一版逻辑架构落实为框架分工，并增加前端设计与现有系统对照。', 'V2.1 将多任务并发纳入必需范围。第 19–23 节规定调度、隔离、资源排队、前端和验收；与前文不一致处以该部分为准。'],
  ['首版同类目串行，VOC 保持在步骤 18 后执行。', '多任务并发调度，单任务内部写节点首版串行；同类目使用隔离工作区，旧共享目录按写资源排队。VOC 保持在各任务步骤 18 后执行。'],
  ['CREATED、RUNNING、WAITING_HUMAN', 'CREATED、QUEUED、RUNNING、WAITING_HUMAN'],
  ['控制锁分层：持久任务所有权 → Runtime 进程锁 → Worker 原类目锁 → 浏览器资源锁。', '控制锁分层：工作区写入所有权 → 任务 Runtime 锁 → Worker 实际工作区锁 → 浏览器资源锁。调度器并行推进多个任务，旧共享目录仍用原类目锁。'],
  ['8. 新旧模式同类目不同时写入，切换先停止与对账。', '8. 新旧模式不能同时写同一工作区；同类目独立工作区可并行。共享目录切换先停止与对账。'],
  ['| M2 属性试点 | 属性子图、checkpointer、账本、所有权 |', '| M2 属性试点 | 属性子图、checkpointer、账本、并发调度与资源队列 |'],
  ['| M3 全流程 | A1–A8、外部对账、Finalizer |', '| M3 全流程 | A1–A8、外部对账、任务工作区隔离、Finalizer |']
];
for (const [from,to] of changes) {
  if (!text.includes(from)) throw new Error('Missing document anchor: ' + from);
  text = text.replaceAll(from,to);
}
text += '\n\n' + fs.readFileSync(path.join(dir,'concurrency-v2.1.md'),'utf8').replace(/^# V2\.1 多任务并发设计补充\s*/,'');
fs.writeFileSync(path.join(docs,'Agent工作流系统架构与前端设计方案-V2.1.md'),text,'utf8');
process.stdout.write('V2.1 architecture assembled.\n');

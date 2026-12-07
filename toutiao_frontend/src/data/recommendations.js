// 本地推荐问题池：基于知识库题材的确定性内容，不调用模型。
const POOL = [
  { type: 'fact', q: '通信技术试验卫星十一号由哪种火箭发射？' },
  { type: 'fact', q: '遥感四十一号卫星是在哪个发射中心发射的？' },
  { type: 'fact', q: 'C919国产大飞机首次东南亚演示飞行是什么时候？' },
  { type: 'fact', q: '2024年春节假期国内旅游出游人次是多少？' },
  { type: 'fact', q: '2023年我国GDP同比增长率是多少？' },
  { type: 'fact', q: '央行降准释放了多少长期资金？' },
  { type: 'fact', q: '大石峡水利枢纽的最大坝高是多少米？' },
  { type: 'fact', q: '引汉济渭黄池沟配水枢纽每年向关中调水多少？' },
  { type: 'summary', q: '帮我汇总同类型的航天发射新闻' },
  { type: 'summary', q: '整理近期水利工程建设相关新闻' },
  { type: 'summary', q: '汇总2024年春节消费相关报道' },
  { type: 'summary', q: '介绍一下最近的人工智能新闻' },
  { type: 'summary', q: '汇总量子科技领域的相关新闻' },
  { type: 'summary', q: '整理2024年经济政策相关报道' },
  { type: 'summary', q: '汇总近期社会民生领域的新闻' },
  { type: 'compare', q: '对比大石峡和引汉济渭两个工程的关键数据' },
  { type: 'compare', q: '比较通信技术试验卫星十一号和遥感四十一号的运载火箭' },
  { type: 'compare', q: '对比2024年春节和春运的出行数据' },
  { type: 'compare', q: '比较博鳌亚洲论坛2024和2025年会的主题' },
  { type: 'compare', q: '对比C919和ARJ21的首次商业飞行' },
  { type: 'stats', q: '知识库里一共有多少条新闻？' },
  { type: 'stats', q: '各分类的新闻数量分别是多少？' },
  { type: 'stats', q: '2024年3月发布了多少条新闻？' },
  { type: 'stats', q: '按月统计一下新闻发布量' },
  { type: 'stats', q: '新闻总浏览量是多少？' },
  { type: 'stats', q: '科技类和财经类新闻各有多少条？' },
  { type: 'timeline', q: '梳理2024年全国两会的主要议程时间线' },
  { type: 'timeline', q: '按时间整理2024年春节假期相关事件' },
  { type: 'timeline', q: '整理C919东南亚演示飞行的时间线' },
  { type: 'timeline', q: '列出2024年水利工程的重要节点' },
  { type: 'timeline', q: '按时间梳理2024年航天发射任务' },
  { type: 'theme', q: '最近科技领域有哪些重要新闻？' },
  { type: 'theme', q: '2024年经济政策有哪些重点？' },
  { type: 'theme', q: '社会民生领域最近有什么新闻？' },
  { type: 'theme', q: '2024年有哪些重大航天任务？' },
  { type: 'theme', q: '最近有哪些人工智能行业动态？' },
  { type: 'theme', q: '近期能源转型相关新闻有哪些？' }
];

function shuffle(items) {
  const result = items.slice();
  for (let i = result.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [result[i], result[j]] = [result[j], result[i]];
  }
  return result;
}

// 每次选 3 条不同类型的问题；previous 避免立即重复。
export function pickRecommendations(count = 3, previous = []) {
  const byType = {};
  for (const item of POOL) {
    if (!byType[item.type]) byType[item.type] = [];
    byType[item.type].push(item);
  }
  const types = shuffle(Object.keys(byType));
  const chosen = [];
  for (const type of types) {
    if (chosen.length >= count) break;
    const candidates = shuffle(byType[type]).filter(item => !previous.includes(item.q));
    if (candidates[0]) chosen.push(candidates[0].q);
  }
  if (chosen.length < count) {
    const rest = shuffle(POOL).filter(item => !chosen.includes(item.q) && !previous.includes(item.q));
    for (const item of rest) {
      if (chosen.length >= count) break;
      chosen.push(item.q);
    }
  }
  return shuffle(chosen).slice(0, count);
}

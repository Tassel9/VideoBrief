// The sample reports are local teaching examples, separate from the user's library.
export const demos = [
  {
    id: 1001, category: '数据结构', title: '二叉树遍历与递归实现', duration: '09:42',
    goal: '对比三种遍历顺序，说明怎样用栈代替递归，并标出对应的讲解片段。',
    notes: [
      ['02:05', 'ASR', '前序遍历', '先访问根节点，再递归访问左子树和右子树。复制一棵树时，可以先创建父节点，再接上两个子节点。'],
      ['05:18', 'OCR', '中序遍历', '按照左子树、根节点、右子树的顺序访问二叉搜索树，可以得到按键值从小到大排列的序列。'],
      ['08:42', 'ASR + OCR', '递归与显式栈', '迭代写法用显式栈保存待访问节点。前序遍历时，先压右子节点，再压左子节点，弹出时就会先访问左侧。']
    ],
    summary: '三种深度优先遍历的区别在于访问根节点的时机。前序先访问根，中序在左右子树之间访问根，后序最后访问根。',
    tip: '画一棵包含五个节点的树，分别写出三种访问序列。再用一个栈模拟前序遍历，核对每次出栈的顺序。',
    prompt: '为什么迭代遍历时先把右子节点压栈？'
  },
  {
    id: 1002, category: '摄影入门', title: '风光摄影中的光影与构图', duration: '08:36',
    goal: '整理风光拍摄的构图和用光技巧，列出可以在日落时实践的方法。',
    notes: [
      ['00:48', 'OCR', '三分构图', '天空的层次丰富时，把地平线放在画面下方的三分线上，给云层保留更多空间。'],
      ['03:26', 'ASR + OCR', '逆光剪影', '对准明亮的天空测光，让人物落入阴影。人物与背景之间留出空隙，轮廓会更清晰。'],
      ['06:52', 'ASR', '蓝调时刻', '日落后保留固定机位，用三脚架和较慢的快门记录冷色环境光与暖色灯光。']
    ],
    summary: '先决定画面要突出什么，再选择地平线的位置和测光区域。同一个机位可以记录日落前后截然不同的明暗层次。',
    tip: '日落前选定机位，每隔五分钟拍一张照片。对比剪影边缘、天空颜色和远处灯光的变化。',
    prompt: '怎样拍出轮廓清晰的逆光剪影？'
  },
  {
    id: 1003, category: '播客制作', title: '用声音的层次讲故事', duration: '07:55',
    goal: '整理播客混音时人声、环境声和配乐的处理顺序，给一个练习建议。',
    notes: [
      ['01:12', 'ASR', '人声', '先单独听人声，把不同录音段落的响度调到接近的水平，保留自然的呼吸和停顿。'],
      ['03:34', 'ASR', '环境声', '剪辑对话时在空隙铺入同一场地录制的底噪，让听众感到人物始终在同一空间。'],
      ['05:58', 'ASR + OCR', '背景音乐', '说话时压低背景音乐，在段落间隙再抬高音量。用音量自动化平滑衔接两种状态。']
    ],
    summary: '人声承载信息，环境声建立空间，配乐提示情绪。按照这个顺序逐层加入素材，更容易找出遮挡人声的部分。',
    tip: '选取一段一分钟的采访，分别导出纯人声、加入环境声和完整配乐三个版本，用手机扬声器比较可懂度。',
    prompt: '说话时如何控制背景音乐的音量？'
  }
].map(item => ({
  ...item,
  filename: item.title + '.mp4',
  status: 'COMPLETED',
  content: [
    '## ' + item.title, item.summary, '## 核心结论',
    ...item.notes.map(([time, , title, text]) => '**' + title + '**　[' + time + ']\n\n' + text),
    '## 练习建议', item.tip
  ].join('\n\n'),
  hits: item.notes.map(([time, source, label, snippet], i) => {
    const [min, sec] = time.split(':').map(Number)
    return { startMs: (min * 60 + sec) * 1000, source, snippet, label, step: i + 1 }
  })
}))

export function matchExamples(demo, query) {
  const terms = [...new Set(query.trim().toLowerCase().replace(/[\s，。！？、,.!?]/g, ''))]
  return demo.hits.map(hit => {
    const text = (hit.label + hit.snippet).toLowerCase()
    const score = terms.filter(term => text.includes(term)).length
    return { ...hit, score }
  }).filter(hit => hit.score >= Math.min(2, terms.length)).sort((a, b) => b.score - a.score)
}

export const DEMO_PLAN = {
  tasks: ['梳理主题并划分讲解片段', '对照语音与画面，提炼关键结论', '核对时间戳和引用，整理练习建议']
}
export const DEMO_TRACE = {
  stageDurationMs: { VIDEO_CONTEXT: 12840, RETRIEVAL: 860, PLANNER: 1150, EXECUTOR: 3420, CRITIC: 1260 }
}
export const DEMO_EVALUATION = {
  structuredValid: true,
  evidenceSupportRate: 0.92,
  criticPassed: true
}

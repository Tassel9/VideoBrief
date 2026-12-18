<script setup>
import { computed, useId } from 'vue'

const props = defineProps({
  mediaId: { type: Number, default: 1001 },
  step: { type: Number, default: 0 }
})

const courses = {
  1001: {
    category: 'DATA STRUCTURES', paper: '#202958', ink: '#FFF2D5', accent: '#FF744B',
    frames: [
      ['二叉树遍历', 'Binary Tree Traversal'],
      ['前序遍历', '根 → 左子树 → 右子树'],
      ['中序遍历', '左子树 → 根 → 右子树'],
      ['显式栈与递归', '用栈记录尚未完成的访问']
    ]
  },
  1002: {
    category: 'PHOTOGRAPHY', paper: '#FF805B', ink: '#361D2F', accent: '#FFF2CD',
    frames: [
      ['光影与构图', 'Light & Composition'],
      ['三分构图', '将主体放在三分线的交点'],
      ['逆光剪影', '对亮部测光，保留主体轮廓'],
      ['蓝调时刻', '捕捉日落后的冷暖对比']
    ]
  },
  1003: {
    category: 'PODCAST', paper: '#C4D7BD', ink: '#113F37', accent: '#FFF4D2',
    frames: [
      ['声音的层次', 'Layers of Sound'],
      ['人声', '让对白清晰、稳定'],
      ['环境声', '用现场声音交代空间'],
      ['背景音乐', '在人声出现时降低音乐音量']
    ]
  }
}

const course = computed(() => courses[props.mediaId] ?? courses[1001])
const chapter = computed(() => course.value.frames[props.step] ? props.step : 0)
const frame = computed(() => course.value.frames[chapter.value])
const night = computed(() => chapter.value === 3)
const landscapeId = useId()

// Node order is top to bottom, then left to right on each level.
const nodes = [
  [700, 116, 49, '#FF744B'],
  [600, 242, 40, '#FFF2D5'], [800, 242, 40, '#9ABEF7'],
  [544, 358, 29, '#9ABEF7'], [656, 358, 29, '#FFF2D5'],
  [744, 358, 29, '#FF744B'], [856, 358, 29, '#FFF2D5']
]
const visits = { 1: [1, 2, 5, 3, 4, 6, 7], 2: [4, 2, 6, 1, 3, 5, 7] }
const waveform = [7, 12, 21, 10, 18, 34, 52, 31, 16, 9, 15, 29, 44, 58, 37, 22, 17, 26, 11,
  6, 14, 27, 16, 33, 46, 32, 15, 11, 24, 39, 54, 33, 22, 11, 15, 22, 13, 7]
</script>

<template>
  <svg class="chapter-cover" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540"
       role="img" :aria-label="frame.join('，')" preserveAspectRatio="xMidYMid slice">
    <rect width="960" height="540" :fill="course.paper" />

    <g :fill="course.ink">
      <circle cx="77" cy="82" r="11" :fill="course.accent" />
      <path d="M93 71a11 11 0 0 1 0 22Z" />
      <text x="121" y="89" font-size="19" font-weight="700" letter-spacing="3.6">{{ course.category }}</text>
      <text x="62" y="259" :font-size="frame[0].length > 5 ? 62 : 73" font-weight="800">{{ frame[0] }}</text>
      <text x="68" y="312" font-size="26" font-weight="500" letter-spacing="0.7" opacity=".86">{{ frame[1] }}</text>
    </g>

    <g v-if="mediaId === 1002">
      <defs>
        <clipPath :id="landscapeId"><rect x="536" y="84" width="336" height="318" /></clipPath>
      </defs>
      <g :clip-path="'url(#' + landscapeId + ')'">
        <rect x="536" y="84" width="336" height="318" :fill="night ? '#303975' : '#FFB368'" />
        <circle cx="760" :cy="chapter === 2 ? 235 : 190" :r="chapter === 2 ? 100 : 65" fill="#FFF2CD" />
        <g v-if="night" fill="#FFF2CD">
          <circle cx="780" cy="173" r="69" fill="#303975" />
          <path d="M614 111l3 14 14 3-14 3-3 14-3-14-14-3 14-3ZM838 204l2 8 8 2-8 2-2 8-2-8-8-2 8-2Z" />
          <circle cx="670" cy="176" r="2.5" /><circle cx="571" cy="190" r="2" />
        </g>
        <path d="M530 306 644 175 782 315H530Z" :fill="night ? '#777CB4' : '#E75436'" />
        <path d="M530 293 619 250 677 274 831 198 883 231V414H530Z" :fill="night ? '#455A94' : '#9B3750'" />
        <path d="M530 317 695 268 845 350 883 337V414H530Z" :fill="night ? '#222856' : '#48233F'" />
        <path d="M530 393 754 324 882 279V415H530Z" fill="#231A35" />
        <path v-if="night" d="M565 365h64m-39-13h66m-40-13h38m-15-12h35" stroke="#FF9A68" stroke-width="5" />
        <g v-if="chapter === 1" stroke="#FFF6E2" stroke-width="2">
          <path d="M648 84V402M760 84V402M536 190H872M536 296H872" />
          <circle cx="760" cy="190" r="8" fill="#361D2F" />
        </g>
        <g v-if="chapter === 2" fill="#231A35">
          <circle cx="771" cy="254" r="9" />
          <path d="M763 265h17l5 28h-5l4 23-8 3-5-23-6 27-8 2 5-32h-5Z" />
        </g>
      </g>
      <path d="M518 117V66h51m270 0h51v51m0 252v51h-51m-270 0h-51v-51"
            fill="none" stroke="#361D2F" stroke-width="5" />
    </g>

    <g v-else-if="mediaId === 1003">
      <g transform="translate(720 233)">
        <circle r="170" fill="#113F37" />
        <path d="M0 0-141-78A161 161 0 0 1-67-146ZM0 0 141 78A161 161 0 0 1 67 146Z" fill="#25594D" />
        <circle v-for="n in 13" :key="n" :r="71 + 7 * n" fill="none"
                stroke="#C4D7BD" :stroke-opacity="n % 4 ? .19 : .51" stroke-width="1.3" />
        <circle r="68" fill="#FFF4D2" />
        <g v-if="chapter === 1" fill="#113F37">
          <rect x="-14" y="-43" width="28" height="56" rx="14" />
          <path d="M-26-8V0a26 26 0 0 0 52 0v-8M0 26v15m-16 0h32" fill="none" stroke="#113F37" stroke-width="6" />
        </g>
        <g v-else-if="chapter === 2">
          <circle cx="18" cy="-21" r="15" fill="#F06D42" />
          <path d="M-49 27-16-24 5 7 22-8 49 27Z" fill="#113F37" />
        </g>
        <g v-else-if="chapter === 3" fill="#113F37">
          <path d="M-20 23V-30L31-41V14H24V-21L-13-13V23Z" />
          <ellipse cx="-27" cy="24" rx="14" ry="11" /><ellipse cx="17" cy="15" rx="14" ry="11" />
        </g>
        <g v-else>
          <path d="M-68 0a68 68 0 0 1 136 0Z" fill="#FF8157" />
          <circle r="11" fill="#113F37" />
        </g>
      </g>
      <rect x="501" y="320" width="388" height="88" fill="#FFF4D2" />
      <g transform="translate(519 364)" stroke-width="5">
        <path v-for="(height, i) in waveform" :key="i" :d="'M' + i * 9.5 + ' ' + (-height / 2) + 'v' + height"
              :stroke="height >= 44 ? '#F06D42' : '#113F37'" />
      </g>
    </g>

    <g v-else-if="chapter === 3">
      <path d="M579 110V387H824V110" stroke="#FFF2D5" stroke-width="5" fill="none" />
      <g v-for="(color, i) in ['#FF744B', '#9ABEF7', '#FFF2D5']" :key="color">
        <rect x="594" :y="147 + 77 * i" width="215" height="70" :fill="color" />
        <text x="701" :y="193 + 77 * i" font-size="30" font-weight="700" text-anchor="middle" fill="#202958">{{ ['C', 'B', 'A'][i] }}</text>
      </g>
      <path d="M644 64V124m-16-16 16 16 16-16m100 16V64m-16 16 16-16 16 16"
            fill="none" stroke="#FFF2D5" stroke-width="5" />
    </g>

    <g v-else>
      <path d="M544 358 600 242 656 358M600 242 700 116 800 242M744 358 800 242 856 358"
            fill="none" stroke="#C7D7FB" stroke-width="5" />
      <g v-for="([x, y, r, color], i) in nodes" :key="i" :transform="'translate(' + x + ' ' + y + ')'">
        <circle :r="r" :fill="color" />
        <text v-if="chapter" y="11" font-size="32" font-weight="700" text-anchor="middle" fill="#202958">
          {{ visits[chapter][i] }}
        </text>
      </g>
      <g v-if="!chapter">
        <path d="M651 116a49 49 0 0 1 98 0Z" fill="#FF9871" />
        <path d="M800 202a40 40 0 0 1 0 80Z" fill="#FFF2D5" />
        <circle cx="656" cy="358" r="16" fill="#202958" />
        <circle cx="600" cy="242" r="16" fill="#FF744B" />
      </g>
      <g fill="none" stroke="#9ABEF7" stroke-width="2">
        <path d="M633 116a67 67 0 0 1 134 0M887 389a44 44 0 0 0 0-62" />
        <path d="M527 126h30m-15-15v30m316-10h22m-11-11v22" />
      </g>
    </g>
  </svg>
</template>

<style scoped>
.chapter-cover {
  display: block;
  width: 100%;
  height: 100%;
  aspect-ratio: 16 / 9;
  font-family: Arial, 'PingFang SC', 'Microsoft YaHei', 'Noto Sans SC', sans-serif;
  user-select: none;
}
</style>

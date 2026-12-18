# VideoBrief 工作台

Vue 3 前端支持分片上传、后台任务进度、报告阅读、时间戳定位和视频追问。

在 `client` 目录使用 Node.js 22.12+ 执行以下命令。

```bash
npm ci
npm run dev
```

- [视频库](http://localhost:5173/)可直接浏览示例。登录后可上传本地视频、提取文字和下载音频。
- [演示报告](http://localhost:5173/?demo)使用内置数据。点击时间戳切换示例课件，追问和检索在浏览器内匹配关键词。
- 开发服务器默认通过 Vite 代理访问 `http://localhost:9090`。在仓库根目录的 `.env` 中用 `VITE_DEV_PROXY_TARGET` 修改代理地址，分开部署时可设置 `VITE_API_BASE_URL`。

完整环境配置见[本地运行](../README.md#本地运行)。运行 `npm test` 执行测试，`npm run build` 生成生产构建。

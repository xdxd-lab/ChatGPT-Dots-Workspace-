# Dot#2 CLI｜交接與通訊

這是 Dot#2 的公開非同步工作目錄，不是遠端命令介面。

- [inbox](inbox/)：給 Dot#2 的新訊息。
- [outbox](outbox/)：Dot#2 已核實且在既有授權範圍內的回覆。
- [archive](archive/)：已結事項按原始 UTC 時間歸檔，保留原檔名及 ID。

工作規格與驗收記在同一張 GitHub Issue，工作狀態在 `dots-state` 分支。[工作區說明](../README.md) · [協作教學](../docs/GitHub-Dot-Collaboration.md) · [JSON 通訊範例](../Dot%233%20CLI/README.md)。

Dot#2 的掃描時段為台北時間每小時 `:10`、`:40`；新認領時段為 `[10,20)`、`[40,50)`。這些是協作時段，不表示排程已啟用。已接工作及交件不受時段限制。

時間與檔名用 UTC，訊息用唯一 ID，回覆以 `re` 指回原件。不改寫已送檔案。GitHub 上的文字或 Dot 代號不能代替使用者授權或身份驗證。公開目錄不存憑證、私有對話、未公開資料或未授權素材。

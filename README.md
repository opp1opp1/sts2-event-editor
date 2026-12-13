# 殺戮尖塔2 事件編輯器（StS2 Event Editor）

給圖片和文案，AI 產生《殺戮尖塔2》的事件（選項、新卡片、新遺物），輸出成可以編譯的 BaseLib 模組專案。
可以匯入現有模組 A，在裡面新增事件 B，或修改事件 A。GUI 和 GUI 背後的 REST API 是同一套，所以 AI 代理也能直接呼叫。

## 快速試用

```bash
./run.sh                    # Windows：.\run.ps1
```

第一次打開後按上面的「AI 設定」填端點、金鑰、選模型（也可以照舊 `cp .env.example .env` 手動填）。

開 http://127.0.0.1:8765 ：左上角「選擇模組」會列出你做的模組和遊戲裡裝的模組。新增模組 → 拖圖片、寫文案 → 生成 → 在右邊預覽點選項走一遍 → 按「編譯並安裝到遊戲」→ 重新啟動遊戲。
API 文件在 http://127.0.0.1:8765/docs 。

`STS2_AI_BASE_URL=mock` 是離線示範模式，不需要金鑰，會回傳固定範本，方便先看流程。

## 模組格式（2026-12-11 查到的）

| 項目 | 狀態 | 內容 |
|---|---|---|
| 引擎與模組形式 | 已確認 | Godot 4.5.1 .NET（C#, net9.0）。模組是 `Slay the Spire 2/mods/<Id>/` 裡的 `<Id>.json` + `<Id>.dll` + `<Id>.pck` |
| 清單欄位 | 已確認 | `id, name, author, description, version, has_pck, has_dll, dependencies, affects_gameplay`；`dependencies` 是 `[{"id": "BaseLib", "min_version": "0.0.0"}]` 這種物件清單（遊戲的 `ModDependency`） |
| C# 命名空間 | 已確認（2026-12-13） | 從 BaseLib 3.4.9 的 DLL 和反編譯的遊戲原始碼查出，見 `app/writers/baselib.py` 的 `FILE_USINGS`。每個產生的 .cs 檔開頭自帶 using；遊戲裡的遺物、卡片、能力用完整名稱（`global::MegaCrit.Sts2.Core.Models.Relics.X`） |
| 創意工坊模組 | 已確認 | 遊戲的 ModManager 會載入 mods 資料夾和 Steam 創意工坊訂閱的模組；同一個 id 兩邊都有時，停用創意工坊那份 |
| 內容 API | 已確認 | BaseLib（NuGet `Alchyr.Sts2.BaseLib`）的 `CustomEventModel`、`CustomCardModel`、`CustomRelicModel`、`[Pool(typeof(...))]` |
| ID 規則 | 已確認 | 命名空間第一段大寫 + `-` + 類別名蛇形，例如 `Test.Scripts.TestCard` → `TEST-TEST_CARD` |
| 在地化 | 已確認 | `<modId>/localization/<lang>/events.json` 等，平面鍵值。事件：`ID.title`、`ID.pages.P.description`、`ID.pages.P.options.O.title/.description`；卡片 `.title/.description`；遺物 `.title/.description/.flavor` |
| 事件寫法 | 已確認 | `GenerateInitialOptions()` 回傳 `Option(方法)`，選項 ID＝方法名轉蛇形；`SetEventState(PageDescription("P"), [...])` 換頁；`SetEventFinished(...)` 結束；事件圖 `CustomInitialPortraitPath` |
| 圖片尺寸 | 部分確認 | 遺物小圖／外框 85×85、大圖 256×256；卡圖 500×380 的倍數；事件圖尺寸沒查到 |
| 遊戲指令 | 大多已確認（2026-12-13） | 回血、最大生命、施加能力（`PowerCmd.Apply<T>(choiceContext, 目標, 數量, 施加者, 來源卡)`）、格擋、能量、抽牌、卡片／藥水獎勵、戰鬥開始與取得遺物的掛鉤，都對過遊戲原始碼。還沒確認：把非詛咒卡加進牌組、移除／升級卡片（目前只留 TODO） |
| 繁中語言代碼 | 未確認 | 簡中是 `zhs`，繁中預設用 `zht` |

產生的 C# 裡，未確認的呼叫都標了 `// UNVERIFIED API`。這些呼叫集中在 `app/writers/baselib.py` 最上面的幾張表，第一次編譯若有錯，改那裡一次、重新匯出，所有事件就一起修好。

主要來源：BaseLib wiki（alchyr.github.io/BaseLib-Wiki）、tutorials.sts2modding.com 的 BaseLib 卡片／遺物／事件教學、GitHub jiegec/STS2FirstMod、Alchyr/ModTemplate-StS2 wiki、RitsuLib 指南。

## 架構

```
GUI (app/static)  ─┐
AI 代理 / 腳本    ─┴─ REST API (FastAPI, app/main.py)
                         │
        ┌────────────────┼──────────────────────┐
   專案模型 (models.py)  AI 生成 (ai/)          匯入 (importers/)
   = 唯一資料來源         OpenAI 相容端點          自家匯出／C# 原始碼／已編譯 pck
        │                 結構化 JSON + 看圖
   寫入器 (writers/)  ← 可替換：目前是 baselib，格式變了就加一個新的
        │
   可編譯的模組專案（csproj、C#、在地化 JSON、圖片、build.ps1）→ 一鍵編譯安裝（dotnet + Godot）
```

- **資料模型**：事件 → 頁面 → 選項 → 效果（獲得／失去金幣、失去／回復生命、最大生命、取得遺物、加卡、加詛咒、卡片獎勵、藥水獎勵、移除／升級卡片、自訂 C#）→ 之後前往哪一頁或結束。卡片和遺物也是資料（費用、類型、傷害、格擋、抽牌、能量、能力、升級、觸發時機）。
- **AI 流程**：系統提示說明事件結構、效果清單、數值平衡和語言，圖片以 data URL 送給看圖模型，要求回傳符合 JSON Schema 的結果。端點不支援 `json_schema` 會自動退到 `json_object`，再退到純文字擷取 JSON；格式不對會帶錯誤訊息重問一次。模型寫的 C# 一律丟掉。
- **圖片**：AI 為事件圖、每張新卡、每個新遺物指定要用第幾張圖、裁哪一塊；匯出時自動做成卡圖 1000×760、遺物 256／85／外框。若設定了 `STS2_IMAGE_API`，新卡和新遺物改用生圖模型畫。
- **金鑰**：從環境變數或 `.env` 讀。「AI 設定」頁存檔時才會寫進 `.env`；金鑰只能寫入，網頁和 API 都讀不到原文。

## AI 設定

按上面的「AI 設定」（或右上角的 AI 標籤）：

- **模型**：文字＋看圖模型、修復別人的模組用的模型（留空＝同一個）、生圖模型。按「從清單選」會列出端點 `/models` 上的模型，可以搜尋，並標出能不能看圖、能不能生圖、是不是推理模型、價格（OpenRouter 才有這些資訊；其他端點只列名稱）。也可以直接打模型名稱。清單會藏起不能用在該欄位的模型：OpenRouter 的 `:batch` 版本（批次 API 專用，要排隊、非同步回傳，不能即時對話）、只做嵌入的、生圖欄位裡不會出圖的；存檔時也會擋下這些，並告訴你該改用哪個。
- **推理程度**：模型預設／關閉推理／低／中／高。對 OpenRouter 送 `reasoning` 參數，對 OpenAI 送 `reasoning_effort`；端點不支援就自動不送。修復這步預設是「低」，因為它要輸出很長的 JSON，推理模型想太久會把輸出額度用完。
- **測試文字模型／測試修復模型**：用目前的設定送一個很小的請求（花一點點 token），確認端點、金鑰、模型都通。
- 存檔後**立刻生效**，不用重新啟動。設定寫進 `.env`：只改有變的那幾行，原本的註解和其他設定保留，舊檔備份成 `.env.bak`。
- 只接受本機（127.0.0.1／localhost）來的變更；其他網站的網頁送來的會被拒絕。要從別台電腦改，請設 `STS2_EDITOR_TOKEN`。
- 如果某個設定是系統環境變數設的，頁面會提醒：在這裡改會立刻生效，但重新啟動後系統的值優先。
- 同樣的功能有 REST API：`GET/PUT /api/settings/ai`、`GET /api/settings/models?target=ai|image&q=&kind=vision|image|reasoning|no_reasoning`、`POST /api/settings/test`。

## 匯入既有模組 A

| 你給的是 | 結果 |
|---|---|
| 這個編輯器匯出的資料夾或 zip | 完整還原（靠 `sts2edit/project.json`） |
| BaseLib C# 原始碼專案 | 找出事件／卡片／遺物，文字可改，原有程式碼原樣保留；新增的事件 B 一起輸出。想用編輯器改事件 A 的效果，按「改由編輯器管理」（原本的自訂程式碼會被取代） |
| 只有已編譯的 json + dll + pck | 從 pck 讀出文字（實驗功能，還沒拿真的 StS2 模組測過），建立依賴 A 的「附加模組」：事件 B 放這裡，事件 A 的文字修改以在地化覆寫輸出。效果無法修改，因為程式碼在 dll 裡 |

## API 範例（給 AI 代理）

```bash
B=http://127.0.0.1:8765/api
# 建模組
curl -s -X POST $B/projects -H 'Content-Type: application/json' \
  -d '{"manifest":{"id":"BoshEvents","name":"Bosh Events"},"languages":["eng","zht"]}'
# 上傳圖片（也可用 /assets/base64 傳 data URL）
curl -s -X POST $B/projects/BoshEvents/assets -F files=@shrine.png
# 生成新事件
curl -s -X POST $B/projects/BoshEvents/generate -H 'Content-Type: application/json' \
  -d '{"text":"一座會說話的神龕，獻血換力量","images":["upload_xxxx.png"]}'
# 修改既有事件
curl -s -X POST $B/projects/BoshEvents/generate -H 'Content-Type: application/json' \
  -d '{"event_id":"WhisperingShrine","text":"代價改成詛咒，獎勵多一個選項"}'
# 直接改資料、看產生的 C#、檢查、匯出
curl -s -X PUT  $B/projects/BoshEvents/events/WhisperingShrine -H 'Content-Type: application/json' -d @event.json
curl -s        $B/projects/BoshEvents/events/WhisperingShrine/code
curl -s        $B/projects/BoshEvents/validate
curl -s -X POST $B/projects/BoshEvents/export -o BoshEvents.zip
# 匯入模組 A
curl -s -X POST $B/projects/import -F file=@ModA.zip
# 重新生成圖片：有生圖 API 就用提示詞重畫，否則從上傳圖片裁切；舊圖保留，用 mode=asset 復原
curl -s        $B/projects/BoshEvents/uploads
curl -s -X POST $B/projects/BoshEvents/cards/ShrineShard/art -H 'Content-Type: application/json' \
  -d '{"mode":"generate","prompt":"a glowing shard of bone, dark shrine"}'
curl -s -X POST $B/projects/BoshEvents/relics/HummingGem/art -H 'Content-Type: application/json' \
  -d '{"mode":"crop","image":"upload_xxxx.png","crop":[0.2,0.1,0.6,0.5]}'
# 一鍵編譯並安裝（wait=true 會等到結束，回傳錯誤清單和可貼回來的 report_text）
curl -s        $B/build/environment
curl -s -X POST $B/projects/BoshEvents/build -H 'Content-Type: application/json' -d '{"wait":true}'
# 或不等：拿 id 後輪詢 GET $B/build/jobs/<id>?since=<next>
# 檢查更新、安裝新版（force=true 會先備份你改過的程式檔再覆蓋）
curl -s        $B/update/check
curl -s -X POST $B/update/apply -H 'Content-Type: application/json' -d '{"force":false}'
# 修復別人的模組：依症狀找兇手（use_ai=false 只用規則），暫時停用／恢復本機模組
curl -s -X POST $B/repair/triage -H 'Content-Type: application/json' -d '{"symptom":"打擊打不出去","use_ai":true}'
curl -s -X POST $B/repair/mods/SomeMod/disable
curl -s        $B/repair/disabled
curl -s -X POST $B/repair/mods/SomeMod/enable
# 打開別人的模組（沒有 dll 的只複製圖片）、照描述修改或修 BUG、換圖、只裝新圖
curl -s -X POST $B/repair/workspaces -H 'Content-Type: application/json' -d '{"mod_id":"SomeMod","wait":true}'
curl -s -X POST $B/repair/workspaces/SomeMod/ai-fix -H 'Content-Type: application/json' -d '{"mode":"modify","instructions":"痛擊護符太強，傷害減半"}'
curl -s        $B/repair/workspaces/SomeMod/images
curl -s -X POST $B/repair/workspaces/SomeMod/images/replace -F id=res://SomeMod/art/relic.png -F fit=cover -F file=@new.png
curl -s -X POST $B/repair/workspaces/SomeMod/images/reset -H 'Content-Type: application/json' -d '{"id":"res://SomeMod/art/relic.png"}'
curl -s -X POST $B/repair/workspaces/SomeMod/install-art
# 模組內容：認出的卡片、遺物、事件、能力、藥水；逐項改數字（改程式碼）和文字（寫進 pck）
curl -s        $B/repair/workspaces/SomeMod/contents
curl -s -X POST $B/repair/workspaces/SomeMod/contents/save -H 'Content-Type: application/json' -d '{"item":"card:IronHeart","numbers":{"var0":"8"},"text":{"zht":{"title":"鐵心"}}}'
curl -s -X POST $B/repair/workspaces/SomeMod/contents/reset-text -H 'Content-Type: application/json' -d '{"item":"card:IronHeart"}'
# 縮圖：max>0 給快取過的 WebP；帶 /images 回傳的 v，瀏覽器就會留著
curl -s "$B/repair/workspaces/SomeMod/images/preview?id=res://SomeMod/art/relic.png&max=240&v=<v>" -o thumb.webp
```

`generate` 加 `"save": false` 可以只看結果不存檔。設定 `STS2_EDITOR_TOKEN` 後每個請求都要帶 `Authorization: Bearer <token>`。

## 編譯並安裝到遊戲（一鍵）

按上方「編譯並安裝到遊戲」，編輯器會依序做：

1. 產生模組原始碼到 `data/builds/<模組>/`，並自動寫好 `local.props`。
2. 找 BaseLib：先找遊戲的 mods 資料夾，再找每個 Steam 遊戲庫的 `steamapps/workshop/content/2868840/`（創意工坊）。兩邊都沒有只會顯示一行說明，模組照樣編譯。
3. `dotnet build -c Release`（訊息固定英文，方便查錯）。
4. Godot `--headless --import`，再 `--export-pack "Windows Desktop"` 打包 pck。
5. 把 `<id>.json`、`<id>.dll`、`<id>.pck` 複製到 `<遊戲>/mods/<id>/`。

輸出會即時顯示。失敗時列出每個錯誤的檔案、行號、那一行程式碼，標出是不是 `UNVERIFIED` 的遊戲 API，點一下可以跳到那個事件或卡片；「複製錯誤報告」貼給 Claude 就能修產生器。
如果是找不到 sts2.dll、0Harmony.dll 或 BaseLib 套件（MSB3245、NU1101 等，或 `MegaCrit`／`BaseLib` 命名空間整個不存在），結果最上面會寫「參考問題（不是程式碼的錯）」並說要檢查哪個路徑；報告裡標 `[REFERENCE]`。
遊戲正在執行時 dll 會被鎖住，安裝那步會請你先關遊戲。

路徑都是自動找的：

| 項目 | 怎麼找 |
|---|---|
| 殺戮尖塔2 | Steam 登錄檔 → `libraryfolders.vdf` 裡每個遊戲庫 → `appmanifest_2868840.acf`；再掃各磁碟常見的 SteamLibrary |
| sts2.dll | 遊戲資料夾裡的 `data_sts2_windows_x86_64`（macOS／Linux 也支援） |
| .NET SDK | PATH、`DOTNET_ROOT`、`C:\Program Files\dotnet`；要 9 以上 |
| Godot .NET | PATH、`GODOT` 環境變數，再掃桌面、下載、文件、Program Files、scoop 等處的 `Godot*mono*.exe`（優先 `_console.exe`、4.5.1）；會執行 `--version` 確認是 .NET 版 |

找不到或找錯時，按「路徑設定」，用「瀏覽…」選一次（或貼路徑），會存在 `data/build_settings.json`，之後都記得。也可以在 `.env` 設 `STS2_GAME_DIR`、`STS2_DOTNET`、`STS2_GODOT`。優先順序：路徑設定 > 環境變數 > 自動偵測。
編輯器是直接呼叫 dotnet 和 Godot，不會執行任何 .ps1，所以不需要 Unblock-File。

不用編輯器也能編：匯出的 zip 裡的 `build.ps1` 會自己從 Steam 找遊戲、寫 `local.props`、編譯、打包、安裝（`-GameDir`、`-Godot` 可指定）。所有給 Windows 的 .ps1 都只用 ASCII，Windows PowerShell 5.1 不會讀壞。

產生的檔案已經自帶需要的 `using`。「模組設定 → 額外的 C# using」只給你自己手寫的程式碼用。舊版編輯器寫的 `GlobalUsings.cs` 和 `ModEntry.cs` 下次匯出時會自動更新。

## 選擇模組：自己的和遊戲裡裝的

左上角的「選擇模組」是唯一的入口：

- **我做的模組**：用這個編輯器建的或匯入的專案，打開就是事件編輯器。
- **遊戲裡裝的模組**：創意工坊和 `mods` 資料夾裡的模組。第一次打開會先備份原檔、把 dll 反編譯成 C#（只有 `pck` 沒有 dll 的模組只複製圖片，不需要 .NET）。打開後跟自己的模組用同一個主畫面：
  - **左邊清單**：事件、卡片、遺物、能力、藥水、其他，可以搜尋；下面是「全部圖片」、「檢查結果」（編譯錯誤、遊戲 log 的錯誤）和收起來的「程式碼」檔案清單。點一項，右下的編輯區就換成它。詳見下面「模組內容」。
  - **右上「AI 修改」**，三個選項：
    - **修改目前選取的**：只送左邊選到的那一項的程式檔，例如選了某張卡寫「傷害改成 6」。
    - **照描述修改整個模組**：例如「痛擊護符太強，傷害減半」。編輯器會用描述裡的名字去 `pck` 裡的翻譯檔找出是哪張卡、哪個遺物，再對到程式檔（找不到時請 AI 從檔案大綱挑，最多送 6 個檔）。
    - **修復 BUG**：下面「修復別人的模組」那套流程。
    - AI 只回傳「找這段、換成那段」的修改，你勾選後才寫入。
  - **換圖**：「全部圖片」或卡片、遺物的編輯區列出 `pck` 裡的圖片，上傳新圖會縮放成原本的尺寸（填滿裁切／完整放進去／拉伸），再重新打包 `pck`。原本的 `pck` 不會改，新的寫在工作資料夾。
  - **安裝**：上面一排按鈕，或右上角的「編譯並安裝到遊戲」。改過程式（包括在「模組內容」改數字）就「編譯並安裝到遊戲」（新圖和文字一起裝）；只換圖或改文字可以按「只裝新圖和文字（不編譯）」。安裝方式和還原跟下面第 5、6 步一樣，創意工坊的原檔不會動。

換圖的限制：

- 加密的 `pck` 不支援（讀不到目錄會直接說）。
- 用顯示卡壓縮格式（DXT、BPTC、ETC2 等）存的圖，有些無法預覽，但一樣可以換。
- 新圖一律存成無損 PNG 格式的貼圖，檔案可能比原本大，畫質不會變差。有 mipmap 的圖會一起重做。
- 卡片、遺物的文字可以在「模組內容」改，寫進 `pck` 的翻譯檔；AI 修改數值時改的是程式。數值如果寫在場景裡，AI 會在「沒處理的地方」說明。
- 預覽縮圖第一次要解碼，之後存在工作資料夾的 `cache/`，瀏覽器也會留著，圖換掉或模組更新才重做。清單只在捲到附近時才載入，一次最多 4 張。
- 只在合成的 `pck` 和照 Godot 4.5 原始碼寫的測試上驗證過，還沒在真的遊戲裡看過換好的圖。

### 模組內容

打開遊戲裡裝的模組後，左邊清單會從反編譯出來的程式和 `pck` 的翻譯檔認出：

- **卡片、遺物、事件、能力、藥水**：類別繼承自遊戲的 `CardModel`、`RelicModel`、`EventModel`、`PowerModel`、`PotionModel`（直接繼承，或經過 BaseLib 的 `CustomCardModel` 之類、模組自己的抽象類別都可以）。名稱和說明從 `pck` 的 `localization/<語言>/cards.json` 等檔案用 BaseLib 的 ID（`前綴-大寫底線名`）對上。
- **圖片配對**，依序：
  1. 程式碼裡寫的圖片路徑，例如 `CustomPortraitPath => "res://Xueli/art/start.png"`；模組自己的父類別用 `$"res://…/{GetType().Name}.png"` 組出來的也算。
  2. 名字：類別名稱（去掉 `Card`、`Relic`、`Potion` 等字尾）、ID、各語言的名稱，大小寫、底線、`_big`／`_small` 之類的字尾都不拘，所以 `SwordOfHumanityCard` 對得到 `sword_of_humanity.png`、`SwordOfHumanity_big.png` 或 `人理之剑.png`。
  3. 都對不上時，編輯區會說明原因、列出名字接近的圖，也可以「從全部圖片挑一張」手動配對（只記在編輯器裡，不會改模組）。左邊清單沒配到圖的標「沒圖」，沒選任何項目時會顯示這個模組的配對率。
- **能改的數字**：程式裡寫死的值，例如卡片費用、`new DamageVar(12m, …)`、`new PowerVar<StrengthPower>(2m)`、`new DynamicVar("Gold", 15m)`、`UpgradeValueBy(4m)`、`EnergyCost.UpgradeBy(-1)`。改完要編譯。
- **能改的文字**：每種語言的名稱、說明、風味文字、事件的頁面和選項。說明裡的 `{Damage}` 之類是遊戲代入數字的位置，改數字後會跟著變。文字和換的圖一起寫進新的 `pck`，不用編譯。
- **只有文字的項目**：`pck` 翻譯檔裡有、程式裡對不上的卡片或遺物（例如只有 pck 沒有 dll 的模組），只能改文字。

認不出來或沒有表單的：

- 新地圖、新營火選項、新先古之民、新角色、怪物等其他新系統：類別名稱結尾是 `Model` 的會列在「其他」，點了之後用上面的「AI 修改」（已選好「修改目前選取的」）寫你想怎麼改。完全不是遊戲模型的（例如 Harmony 修補）不會列出，用「照描述修改整個模組」。
- 算出來的數值（例如「每有一張牌加 2」寫在效果程式裡）和效果本身：表單只列寫死的數字，效果要用 AI 改。
- 翻譯放在 `.translation`、`.csv` 或程式裡寫死的文字：不會出現在文字欄位。
- 混淆過、名稱被改掉的模組：類別和翻譯對不上，多半只會看到「只有文字」的項目。

## 修復別人的模組

遊戲改版後別人的模組壞掉，而你手上只有它的 `json`、`dll`、`pck` 時，從「選擇模組」打開它按「修復 BUG」。不知道是哪個模組壞掉時，按上面的「看遊戲 log」，或選擇模組裡的「看遊戲 log 找出來」：

1. **看 log**：先開一次遊戲，讓模組出錯，關掉遊戲後讀 `godot.log`（自動找 `%APPDATA%\SlayTheSpire2\logs` 等位置，也可以直接貼上內容）。會按模組列出錯誤：Harmony 修補失敗、找不到方法／欄位等。錯誤算在呼叫堆疊裡最內層的那個模組。
   - **不知道該修哪個**：在「症狀」寫你在遊戲裡看到的問題（例如「打擊打不出去」「選角色後卡住」「沒有聲音」），按「依症狀排序」，跟症狀有關的錯誤會排到最前面，並標出符合的地方；按「請 AI 判斷是哪個模組」會再把錯誤摘要送給修復用模型，排出可能性和建議。
   - **根源和連帶錯誤**：一個遊戲動作（例如出一張打擊）在某個模組的程式裡出錯後，遊戲會接著記好幾次「… is in invalid state Finished!」，那些錯誤的堆疊只有遊戲自己的程式。編輯器會用同一個動作編號找回先前「completed with exception」那條，把連帶錯誤算給它的模組，標成「根源」和「連帶錯誤」，排序時根源排第一。
   - **怎麼決定是誰**：先看堆疊裡有沒有哪個模組自己的命名空間或組件；連帶錯誤跟著根源；都沒有時才用 Harmony 修補去猜。模組自己印的警告（例如「could not bind Hook.ModifyHpLost」）也會列出來，影響最多算「只影響附加功能」。
   - **影響**欄：「影響玩法」（出牌、戰鬥、存讀檔的執行錯誤）、「可能影響」（畫面或跟戰鬥有關的修補沒套上）、「只影響外觀或附加功能」（聲音、皮膚、文字，或修補沒套上但遊戲照常）。沒有症狀時依這個排序。
   - **從 Harmony 修補追兇手**：錯誤發生在遊戲本身的程式裡（堆疊上沒有任何模組）時，會讀每個模組 dll 裡的 `[HarmonyPatch]` 和程式裡用到的方法名稱，看誰修補了堆疊上的遊戲方法（`DMD<…>`、`_Patch1` 這類被修補過的方法最可信），把錯誤算給它，並寫明是追出來的。
   - **暫時停用**：用來確認兇手——停用最上面那個，重開遊戲試，好了就是它。
     - 本機模組（`mods` 資料夾裡的，包括修正版）：把資料夾移到旁邊的 `mods_disabled_by_sts2edit`，不刪除，按「恢復」放回去。要先關掉遊戲。停用修正版時，遊戲會改用創意工坊那份。
     - 創意工坊模組：編輯器不動它的檔案，會告訴你在遊戲裡「設定 → 模組設定」取消勾選後重開遊戲，或在 Steam 的遊戲屬性 → 工作坊取消勾選。遊戲自己的停用設定存在哪裡、什麼格式還不確定，所以編輯器不去改它。
2. **打開（反編譯）**：先把原檔備份到 `data/repair/<模組 id>/original/`，用 ilspycmd 把 dll 反編譯成 C#，再建一個對你目前的 `sts2.dll`、BaseLib 和它依賴的模組編譯的專案。
3. **問題**：按「編譯檢查」列出編譯錯誤；另外對照遊戲的 dll，找出編譯器抓不到的地方（Harmony 修補的目標方法、參數名稱、`___欄位`，以及 `AccessTools`／`GetMethod` 用名字找的成員）；log 裡的錯誤會對到原始碼的行。
4. **修復 BUG**：會一起送出 log 指到的檔案，就算它沒有編譯錯誤，例如 Harmony 訊息裡點名的修補類別（`…HypnosisOverkillDamagePatch::TargetMethod()`）、堆疊上屬於這個模組的每個方法、模組自己印出警告的那個檔案。把錯誤、相關程式碼和遊戲裡對應型別的實際寫法送給「AI 設定」裡的修復用模型，它只回傳「找這段、換成那段」的修改。每一個修改都會先檢查套不套得上，顯示差異，你勾選後才寫入。也可以直接在編輯區手改，「復原上一步」可以退回。
5. **編譯並安裝到遊戲**：換掉 dll；換過圖的話也換掉 `pck`；`json` 用原本的。
   - 創意工坊的模組：裝成 `mods/<id>/` 的本機副本。遊戲遇到兩邊同 id 時會停用創意工坊那份，所以創意工坊的原檔完全不會改。
   - 本來就在 mods 資料夾的模組：先把原本的備份到 `data/repair/<id>/backups/`，再換掉。
   - 修正版資料夾裡有 `.sts2edit-repair.txt` 標記；作者之後更新了創意工坊的版本，列表會提醒你。
6. **還原原版**：移除修正版（創意工坊模組）或放回備份（本機模組）。只會動有標記的資料夾。
7. **遊戲裡換成別的版本**：如果你自己把作者的新版放回遊戲（或作者更新了），打開工作區會提醒「遊戲現在載入的跟這裡打開的不是同一份」。標記檔裡記了裝進去的 dll／pck 的雜湊，對不上就不算修正版：「還原原版」不會刪它，安裝前會先備份它。按「改用遊戲裡這份」會用遊戲現在載入的那份重新備份和反編譯，換過的圖保留，改過的程式碼另存在 `data/repair/<id>/old-src/`。

需要 .NET SDK 和反編譯工具 ilspycmd（不需要 Godot）。沒有 ilspycmd 時按「安裝 ilspycmd」，會用 `dotnet tool install ilspycmd --version 9.1.0.7988 --tool-path data/tools` 裝在編輯器自己的資料夾，不會裝到系統裡。修好的版本只給你自己用，編輯器不會上傳或發布任何東西。

限制：

- 推理模型（例如 DeepSeek 的推理版）可能把輸出額度全花在思考、回覆是空的。這時會自動把推理調低、再關掉重試；還是不行就在「AI 設定」把修復用模型換成不推理的模型。
- 反編譯出來的程式偶爾會有編譯不過的寫法（反編譯器的問題，不是模組的）。已知的幾種會在反編譯後和每次編譯前自動改掉，例如 `(KeyValuePair<A, B>)(ref item)` 改成 `item`、編譯器保留的 `[Nullable]`／`[RefSafetyRules]` 屬性；其他的一樣會出現在編譯錯誤裡，可以請 AI 或手動修。
- 程式部分只重新編譯 dll。如果壞的是 `pck` 裡的場景或腳本，這個流程修不到；`pck` 裡只有圖片可以換。
- 混淆過的模組反編譯出來很難讀，AI 也比較難修。
- 沒有做直接改 IL 的修補，全部是「反編譯 → 改 C# → 重新編譯」。
- 症狀比對是關鍵字規則（打擊／防禦／出牌／抽牌／能量／遺物／藥水／地圖／事件／商店／存檔／卡住／當機／聲音／畫面等），沒寫到的說法要靠 AI 判斷。影響程度是從錯誤訊息猜的，不是實際跑遊戲量出來的。
- Harmony 追蹤只看得到寫在屬性上的目標，和程式裡以字串寫死的方法名稱；執行時才組出來的目標找不到。

## 重新生成圖片

事件圖、卡圖、遺物圖旁邊都有「重新生成」：

- 有設定生圖 API（`.env` 的 `STS2_IMAGE_API`、`STS2_IMAGE_MODEL`）：可以先改提示詞，再按「重新生成」。
- 沒設定：從專案上傳過的圖片（或新上傳一張）選一張，在圖上拖曳選範圍。卡圖固定 1000:760、遺物固定 1:1，事件圖不限。
- 每次都存成新檔，舊圖保留，「復原上一張」可以換回來。

## 檢查更新

右上角的「檢查更新」會去問 GitHub 上 `opp1opp1/sts2-event-editor` 的預設分支有沒有新版，列出新版的 commit 訊息，再按「下載並更新」就裝好。開網頁時也會在背景檢查，有新版會在右上角出現「有新版可用」（設 `STS2_UPDATE_CHECK=0` 可關掉）。更新來源只有這個 repo，不接受其他網址。

- **用 git clone 下來的**：用 `git fetch` + 快轉合併。你自己的 commit 不會被蓋掉，有的話會請你手動 `git pull`。
- **用 zip 解壓的**：下載該版本的 zip，只換程式檔。zip 裡的 `.update-manifest.json` 記了每個檔案原本的樣子，用來判斷你有沒有手改過。
- 不會動：`.env`、`.venv`、`data/`（和 `STS2_DATA_DIR` 指的資料夾）、你自己加的檔案。
- 你手改過的程式檔：先停下來列給你看；按「備份後強制更新」才會覆蓋，舊檔備份在 `data/update-backups/<時間>/`。
- `requirements.txt` 有變：自動 `pip install -r requirements.txt`。
- 更新後：用 `run.ps1`／`run.sh` 啟動的會自動重啟，網頁自己重新整理。用其他方式啟動的，請關掉再重開。

做發布用的 zip：`python tools/build_zip.py`（要先 commit，zip 會帶上 manifest）。

## 測試

```bash
python3 tests/test_flow.py   # 建立→生成→手改→匯出→再匯入→AI 修改→新增事件 B→當成外來原始碼匯入
python3 tests/test_pck.py    # 已編譯模組（pck v2/v3）匯入
python3 tests/test_build.py  # 模擬 Steam、dotnet、Godot：偵測、一鍵編譯安裝、錯誤解析、取消；重新生成圖片
python3 tests/test_update.py # 檢查更新：zip 版、git 版、手改檔案保護、API
python3 tests/test_repair.py # 修復別人的模組：假遊戲改版 → log → 反編譯 → AI 修正 → 編譯安裝 → 還原
python3 tests/test_settings.py # AI 設定頁：寫 .env 保留註解、立即生效、金鑰不回傳、擋其他網站、模型清單
python3 tests/test_triage.py  # 該修哪個模組：症狀排序、影響程度、從真的 dll 讀 Harmony 修補追兇手、停用與恢復
python3 tests/test_art.py     # 換圖和照描述修改：pck v2/v3 重新打包、貼圖編解碼、只有 pck 的模組、找出要改的程式檔、縮圖快取
python3 tests/test_contents.py # 模組內容：從反編譯程式和 pck 翻譯認出卡片／遺物／事件、改數字和文字、寫回 pck；有 dotnet 和 ilspycmd 時用真的反編譯結果測
```

都用離線示範模式，不需要金鑰。`test_build.py` 用假的 dotnet／Godot 執行檔，所以真正的編譯還要在你的電腦上跑一次。`test_repair.py` 會用真的 dotnet 和 ilspycmd 編譯一個假的 sts2.dll（v1、v2 兩版）和一個用 v1 編譯的模組；沒有這兩個工具時跳過完整流程那段。

## 還沒做的

- 沒有在真的遊戲裡編譯、跑過（這台機器沒有遊戲和 .NET）。一鍵編譯的流程是用模擬的 dotnet／Godot 測的；第一次在你的電腦按下去，可能還要依錯誤調整（例如 Godot 匯出需要的設定、`UNVERIFIED` 的呼叫）。
- 換圖產生的貼圖和 `pck` 只照 Godot 4.5 的原始碼和自己做的測試檔驗證過，沒有在真的遊戲裡載入過。
- 「模組內容」的辨識是用自己寫的 BaseLib 風格測試模組（真的編譯再用 ilspycmd 反編譯）驗證的，還沒對真的別人的模組跑過；寫法不同的模組可能有項目或數字認不出來。
- 「修復別人的模組」是用假的遊戲 dll 和自己寫的測試模組在 Linux、.NET 8 上測的，還沒對真的遊戲、真的 BaseLib、Windows 跑過。
- 推理程度的參數和「AI 設定」的模型清單是照 OpenRouter 的文件和回應格式做的，用模擬的回應測過，沒有用真的金鑰跑過推理模型。
- 移除／升級卡片的選擇介面、戰鬥事件、限定章節的寫法還沒有可靠範例。
- 選項的條件（例如金幣不足不能選）尚未支援。

# MediaForge Browser Extension & Floating Video Popup
## គាំទ្រ Brave, Chrome, Edge, Opera, Vivaldi, Arc, និង Firefox

Extension នេះភ្ជាប់ Browser របស់អ្នកទៅកាន់កម្មវិធី **MediaForge Downloader** ដើម្បីផ្ដល់បទពិសោធន៍ទាញយកដូច **IDM (Internet Download Manager)**៖
- **ចាប់យកវីដេអូស្វ័យប្រវត្តិ (Stream Sniffer):** ចាប់យក HLS (`.m3u8`), MPEG-DASH (`.mpd`), និងឯកសារវីដេអូ/សំឡេងផ្ទាល់ (`.mp4`, `.webm`, `.mkv`, `.mp3`)។
- **ប៊ូតុងទាញយកអណ្ដែតលើវីដេអូ (Floating Video Panel):** បង្ហាញប៊ូតុង **[ ⚡ Download Video ▾ ]** នៅលើវីដេអូ YouTube, Facebook, TikTok, KissKH, FlickReels និងវេបសាយផ្សេងៗ។
- **ចាប់យកការទាញយកឯកសារធំៗ (File Download Takeover):** ចាប់យកការទាញយកឯកសារ `.exe`, `.msi`, `.iso`, `.zip`, `.rar`, `.7z`, `.pdf` មកទាញយកក្នុង MediaForge ដោយល្បឿនលឿន 16-Segments។
- **បញ្ជូន Cookies & Headers ស្វ័យប្រវត្តិ:** គាំទ្រការទាញយកវីដេអូដែលត្រូវការគណនី Login។

---

## 🦁 ១. របៀបដំឡើងក្នុង Brave Browser (Recommended)
1. នៅក្នុងកម្មវិធី MediaForge ចូលទៅកាន់ **Settings -> General -> Browser Extension** រួចចុចប៊ូតុង **Extension Folder** (ដើម្បីបើកថត `browser_extension`)។
2. បើក **Brave Browser** រួចវាយអាសយដ្ឋាននេះក្នុងរបារខាងលើ៖
   ```text
   brave://extensions
   ```
3. នៅជ្រុងខាងលើស្តាំដៃ ចុចបើកកុងតាក់ **Developer mode** ឱ្យទៅជា **ON**។
4. នៅជ្រុងខាងលើឆ្វេងដៃ ចុចប៊ូតុង **Load unpacked**។
5. ជ្រើសរើសថត **`browser_extension`** (ក្នុងថតកម្មវិធី MediaForge របស់អ្នក) រួចចុច **Select Folder**។
6. *(គន្លឹះបន្ថែម៖ ចុចរូបរាង Jigsaw Puzzle 🧩 នៅជ្រុងขวาលើរបស់ Brave រួចចុច Pin 📌 លើ **MediaForge Video Downloader**)*។

---

## 🌐 ២. របៀបដំឡើងក្នុង Google Chrome / Chromium
1. បើក Chrome រួចវាយអាសយដ្ឋាន៖
   ```text
   chrome://extensions
   ```
2. បើក **Developer mode (ON)** នៅជ្រុងខាងលើស្តាំដៃ។
3. ចុច **Load unpacked** រួចជ្រើសរើសថត **`browser_extension`**។

---

## 🌊 ៣. របៀបដំឡើងក្នុង Microsoft Edge
1. បើក Edge រួចវាយអាសយដ្ឋាន៖
   ```text
   edge://extensions
   ```
2. បើក **Developer mode (ON)** នៅរបារខាងឆ្វេង។
3. ចុច **Load unpacked** រួចជ្រើសរើសថត **`browser_extension`**។

---

## 🔴 ៤. របៀបដំឡើងក្នុង Opera / Opera GX / Vivaldi / Arc / Whale
1. បើកទំព័រ Extensions តាម Browser របស់អ្នក៖
   - **Opera / Opera GX:** `opera://extensions`
   - **Vivaldi:** `vivaldi://extensions`
   - **Arc Browser:** `arc://extensions`
   - **Naver Whale:** `whale://extensions`
2. បើក **Developer mode (ON)**។
3. ចុច **Load unpacked** រួចជ្រើសរើសថត **`browser_extension`**។

---

## 🦊 ៥. របៀបដំឡើងក្នុង Mozilla Firefox / Zen Browser / Waterfox
1. បើក Firefox រួចវាយអាសយដ្ឋាន៖
   ```text
   about:debugging#/runtime/this-firefox
   ```
2. ចុចប៊ូតុង **Load Temporary Add-on…**។
3. ជ្រើសរើសឯកសារ `manifest.json` ដែលនៅក្នុងថត **`browser_extension/firefox`** (រៀបចំរួចជាស្រេចដោយមិនចាំបាច់ប្ដូរឈ្មោះឯកសារឡើយ)។

---

## ℹ️ ៦. ចំពោះ Internet Explorer (IE)
- **Internet Explorer (IE 11)** ត្រូវបានក្រុមហ៊ុន Microsoft បញ្ឈប់ការគាំទ្រជាផ្លូវការ (Retired) តាំងពីឆ្នាំ ២០២២ ហើយមិនគាំទ្របច្ចេកវិទ្យា WebExtensions ទំនើប (Manifest V3) ឡើយ។
- ប្រសិនបើលោកអ្នកធ្លាប់ប្រើ IE សូមប្រើ **Microsoft Edge** ជំនួសវិញ (ដែលដំណើរការលើ Chromium Engine ដូច Chrome/Brave) ហើយអាចដំឡើង extension នេះបាន ១០០%។

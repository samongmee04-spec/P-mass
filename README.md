# P mass

ลงคลิปมิสซาจาก Facebook ของคุณพ่อพงษ์เทพ ขึ้นช่อง YouTube ของคุณพ่อ จากลิงก์ที่ส่งให้
ทำงานบน GitHub Actions ทั้งหมด ไม่ต้องเปิดคอมพิวเตอร์และไม่มีค่าใช้จ่าย

## ทำงานอย่างไร

1. วางลิงก์ไลฟ์ Facebook ในแชทโปรเจกต์ Mass → Claude สั่ง workflow **P mass** พร้อมลิงก์นั้น
2. ถ้ายังไลฟ์อยู่ รอบนั้นจะเช็กทุก 5 นาทีจนไลฟ์จบ (รอได้สูงสุด 5 ชั่วโมง) แล้วค่อยดาวน์โหลด
3. ตั้งชื่อคลิปตามรูปแบบเดิม (ไม่เกิน 100 ตัวอักษร) และใช้ข้อความ Facebook เต็มเป็นคำอธิบาย
   `มิสซาวัด น.อันนา ท่าจีน วันจันทร์ที่ 23 พ.ย. 2026 : 6.30 น ระลึกถึงน.เคลเมนต์ที่1 และน.โคลัมบัน`
4. อัปโหลดขึ้น YouTube (ไม่แจ้งเตือนผู้ติดตาม) แล้ว **ลบไฟล์วิดีโอทันที** วิดีโอไม่เคยถูกเก็บใน GitHub
5. Claude อ่านผลแล้วตอบในแชท ไม่มีการเช็กเมล ไม่มีการส่งอีเมล และไม่มีตารางเวลา

### ผลลัพธ์

บันทึกใน `state/processed.json` และบรรทัด `RESULT: {...}` ในล็อก/หน้าสรุปของรอบนั้น
(รอบที่ลงคลิปไม่สำเร็จก็ยังขึ้นเป็นสีเขียว เพื่อไม่ให้ GitHub ส่งอีเมล ให้ดูที่ `status`)

| `status` | ความหมาย |
|---|---|
| `done` | ขึ้น YouTube แล้ว ดูลิงก์ที่ `youtube_url` |
| `skipped_duplicate` | มีคลิปชื่อนี้บน YouTube อยู่แล้ว ไม่ได้อัปซ้ำ |
| `not_public` | โพสต์ไม่เป็นสาธารณะ ต้องโหลดไปลงเอง |
| `failed` | ผิดพลาดอย่างอื่น ดู `last_error` |
| `waiting` | รอครบ 5 ชั่วโมงแล้วไลฟ์ยังไม่จบ ให้สั่งใหม่ |

---

## ตั้งค่าครั้งเดียว (ประมาณ 30 นาที)

### ขั้น 1: Google Cloud (อนุญาตให้โปรแกรมอัปโหลดเข้าช่อง YouTube)

1. ไปที่ https://console.cloud.google.com → สร้างโปรเจกต์ใหม่ ชื่อ `P mass`
2. เมนู **APIs & Services → Library** → ค้นหา **YouTube Data API v3** → กด **Enable**
3. เมนู **Google Auth Platform** (หรือ OAuth consent screen)
   - **Branding:** ตั้งชื่อแอป `P mass` และใส่อีเมลของคุณ
   - **Audience:** เลือก **External** → กด **Publish app** ให้สถานะเป็น **In production**
     (สำคัญมาก: ถ้าค้างที่ Testing สิทธิ์จะหมดอายุทุก 7 วัน)
   - **Clients → Create client** → ประเภท **Web application**
     → Authorized redirect URIs ใส่ `https://developers.google.com/oauthplayground`
     → กด Create แล้วจด **Client ID** และ **Client secret**

### ขั้น 2: รับ Refresh token (เลือกช่องของคุณพ่อ)

1. เปิด https://developers.google.com/oauthplayground
2. กดรูปเฟือง ⚙️ มุมขวาบน → ติ๊ก **Use your own OAuth credentials** → วาง Client ID และ Client secret
3. ช่องด้านซ้าย "Input your own scopes" วางข้อความนี้ แล้วกด **Authorize APIs**
   ```
   https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly
   ```
4. ล็อกอิน → **เลือกช่อง YouTube ของคุณพ่อ** (ไม่ใช่ช่องของคุณเอง)
   - ถ้าไม่เห็นช่องคุณพ่อในรายการ แปลว่าต้องให้คุณพ่อล็อกอินทำขั้นนี้เองครั้งเดียว
5. ถ้าเจอข้อความ "Google hasn't verified this app" → กด **Advanced** → **Go to P mass** → **Allow**
6. กด **Exchange authorization code for tokens** → คัดลอก **Refresh token**

### ขั้น 3: ใส่รหัสใน GitHub

ใน repo นี้ไปที่ **Settings → Secrets and variables → Actions → New repository secret**
แล้วเพิ่มทีละตัว (รหัสพวกนี้ถูกซ่อน ไม่มีใครเห็นแม้ repo จะเป็นสาธารณะ)

| ชื่อ | ค่า |
|---|---|
| `YT_CLIENT_ID` | Client ID จากขั้น 1 |
| `YT_CLIENT_SECRET` | Client secret จากขั้น 1 |
| `YT_REFRESH_TOKEN` | Refresh token จากขั้น 2 |
| `FB_COOKIES` | (ไม่บังคับ) ใช้เมื่อ Facebook บล็อก ดูหัวข้อ "ถ้า Facebook บล็อก" |

### ขั้น 4: ทดสอบ

1. แท็บ **Actions** → **P mass** → **Run workflow**
2. ช่องลิงก์: วางลิงก์ไลฟ์ล่าสุดของคุณพ่อ และติ๊ก **ทดสอบเท่านั้น** → Run
3. ภายในไม่กี่นาที เปิดหน้าสรุปของรอบนั้น จะเห็น `dry_run_ok` พร้อมชื่อคลิปที่จะใช้

---

## ใช้งานประจำวัน

- วางลิงก์ไลฟ์ในแชทโปรเจกต์ Mass แล้วรอคำตอบในแชท
- สั่งเองก็ได้: Actions → P mass → Run workflow → วางลิงก์ → Run (ไม่ต้องติ๊กทดสอบ)
- ความเป็นส่วนตัวของคลิปตั้งที่ Settings → Secrets and variables → Actions → **Variables** → `YT_PRIVACY`
  (`public`, `unlisted` หรือ `private`)

## ถ้าโพสต์ไม่เป็นสาธารณะ

ให้คุณพ่อตั้งโพสต์เป็นสาธารณะ หรือโหลดคลิปไปลงเอง หรือถ้าเกิดบ่อย ใส่คุกกี้ Facebook:

1. ใช้ **บัญชี Facebook สำรอง** (ไม่ควรใช้บัญชีหลัก) ที่ติดตามคุณพ่อ ล็อกอินใน Chrome
2. ติดตั้งส่วนขยาย **Get cookies.txt LOCALLY** → เปิด facebook.com → Export
3. คัดลอกข้อความทั้งหมดในไฟล์ไปใส่ secret ชื่อ `FB_COOKIES`

## ค่าใช้จ่าย

ฟรีทั้งหมด: GitHub Actions, yt-dlp และ YouTube Data API
แนะนำให้ตั้ง repo เป็น **Public** เพราะ GitHub Actions ไม่จำกัดนาทีสำหรับ repo สาธารณะ
(รหัสใน Secrets ยังถูกซ่อนเหมือนเดิม) ถ้าเป็น Private จะมีโควตาฟรี 2,000 นาทีต่อเดือน ซึ่งพอใช้แต่เกือบเต็ม

## ไฟล์ในโปรเจกต์

| ไฟล์ | หน้าที่ |
|---|---|
| `pmass.py` | โปรแกรมหลัก: รอไลฟ์จบ ดาวน์โหลด อัปโหลด |
| `title_rules.py` | กฎตั้งชื่อคลิปและย่อชื่อให้ไม่เกิน 100 ตัวอักษร |
| `.github/workflows/pmass.yml` | ขั้นตอนที่รันบน GitHub |
| `state/processed.json` | รายชื่อคลิปที่ทำแล้ว (ไม่มีวิดีโอ) |
| `tests/` | ชุดทดสอบ (`python -m pytest tests`) |

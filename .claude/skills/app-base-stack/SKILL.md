---
name: "app-base-stack"
description: "존박의 개인·업무 웹앱을 새로 만들거나 기존 앱을 점검할 때 사용. GitHub+Netlify+Firebase+환경변수 기본 구조와 키·데이터·계정 분리 점검표를 적용한다."
---

# 존박 앱 기본 구조

원칙은 세 가지다. **코드·데이터·비밀번호를 따로 둔다. 업무 앱의 계정은 회사 자산으로 묶는다. 고친 것은 자동 점검을 통과해야만 실제 사이트에 나간다.**

사용자는 "존박"이라고 부르고, 예시 이름은 항상 "홍길동"을 쓴다. 화면은 기능이 늘어도 단순하게, 디자인은 세련되게 만든다. 사용자는 휴대폰·아이패드 위주로 쓰므로 모든 화면은 모바일 우선이다.

먼저 모드를 정한다.
- 새 앱을 만든다 → **A. 새 앱 만들기**
- 이미 있는 앱(GitHub 저장소)을 고치거나 점검한다 → **B. 기존 앱 점검**

---

## A. 새 앱 만들기

### 1. 역할 나누기

| 층 | 쓰는 것 | 하는 일 |
|---|---|---|
| 코드 | GitHub (junkim10293847, 업무 앱은 회사 조직 계정) | 버전 관리. 데이터·키는 절대 넣지 않음 |
| 배포 | Netlify (GitHub 연결, push하면 자동 배포) | 화면 + Netlify Functions(서버 쪽 코드) |
| 비밀번호·API 키 | Netlify 환경변수 ("Contains secret values" 표시) | Functions 안에서만 읽음 |
| 로그인·DB | Firebase Authentication + Firestore | 여러 사람이 쓰거나 사람마다 볼 수 있는 게 다를 때 |
| 간단한 DB | Google Apps Script + 시트/드라이브 | 혼자 쓰거나 권한 구분이 필요 없을 때 |

### 2. 어떤 DB를 쓸지 고르는 기준

- **혼자 쓰는 앱** → localStorage 또는 Apps Script. Firebase는 과하다.
- **여러 명이 쓰지만 모두 같은 걸 봐도 되는 앱** (스터디 등) → Apps Script도 충분. 단 사용자가 컴퓨터에 익숙하지 않으면 로그인을 붙이지 말고 닉네임 방식을 유지한다.
- **사람마다 볼 수 있는 게 다른 앱** (인사평가, 급여, 거래처별 원가) → **반드시 Firebase Auth + 보안 규칙**. 회사 앱은 회사 도메인 계정만 로그인되게 한다.

### 3. 키 보관 규칙 (가장 중요)

- 브라우저에서 도는 코드(index.html, app.js)에 들어간 값은 **누구나 볼 수 있다**. 환경변수로 빌드 때 넣어도 화면 코드에 박히면 공개된 것이다.
- 그래서 Gemini·Claude·증권사(KIS) 같은 키는 **Netlify Functions 또는 Apps Script 스크립트 속성**에만 두고, 화면은 그 함수를 부른다.
- 예외: Firebase 웹 설정값(apiKey 등)은 비밀이 아니다. 프로젝트를 가리키는 값일 뿐이고, 실제 보호는 보안 규칙이 한다. 화면 코드에 넣어도 된다.
- GitHub Actions에서 쓰는 키는 GitHub Secrets에만.
- AI 키를 쓰는 함수에는 하루 호출 한도를 둔다 (예: 하루 300회).

### 4. 파일 뼈대

```
앱이름/
├─ index.html            화면 (모바일 우선)
├─ app.js
├─ netlify.toml          배포 설정
├─ netlify/functions/    키가 필요한 일 (AI 호출 등)
│   └─ ai.mjs
├─ firestore.rules       (Firebase 쓰는 경우)
├─ tests/smoke.js        배포 전 자동 점검
├─ .github/workflows/release.yml
├─ .gitignore            .env, node_modules, 개인 데이터
└─ README.md             처음 설정·매주 할 일을 쉬운 말로
```

netlify.toml:
```toml
[build]
  publish = "."
  functions = "netlify/functions"
```

netlify/functions/ai.mjs (키는 환경변수에서만 읽음):
```js
export default async (req) => {
  const key = process.env.GEMINI_API_KEY;   // Netlify 환경변수, 코드에 없음
  const { prompt } = await req.json();
  const r = await fetch(
    'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=' + key,
    { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ contents: [{ parts: [{ text: prompt }] }] }) });
  return new Response(await r.text(), { headers: { 'Content-Type': 'application/json' } });
};
```

firestore.rules (전부 막고 필요한 것만 연다):
```
rules_version = '2';
service cloud.firestore {
  match /databases/{db}/documents {
    match /{doc=**} { allow read, write: if false; }
    // 본인 데이터만
    match /users/{uid}/{rest=**} {
      allow read, write: if request.auth != null && request.auth.uid == uid;
    }
    // 회사 앱: 회사 도메인 계정만
    // allow read: if request.auth.token.email.matches('.*@pio-pharm[.]com$');
  }
}
```
규칙은 앱을 다 만든 뒤가 아니라 컬렉션을 만들 때마다 같이 쓴다.

### 5. 배포 전 자동 점검 (dev → main)

고친 내용은 `dev` 가지에 올리고, GitHub Actions가 점검을 통과할 때만 `main`(실제 사이트)에 합친다. 점검 순서:

0. **키 노출 점검** — 아래 패턴이 코드에 있으면 실패
   ```bash
   git grep -nIE '(AIza[0-9A-Za-z_-]{35}|sk-ant-[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{32,}|ghp_[0-9A-Za-z]{36}|github_pat_[0-9A-Za-z_]{40,}|-----BEGIN [A-Z ]*PRIVATE KEY)' -- . ':!firebase-config.js'
   ```
   (Firebase 웹 설정 파일은 비밀이 아니므로 제외)
1. 코드 문법 점검 (`node --check`)
2. 휴대폰 화면 크기로 주요 기능 눌러 보기 (Playwright, `tests/smoke.js`)
3. 모두 통과하면 main에 합침. 결과는 Actions 요약에 ✅/❌

### 6. 계정·자산 (업무 앱)

- 회사 업무 앱(인사·급여·원가)은 개인 GitHub이 아니라 **회사 조직 계정**, Firebase·Netlify도 회사 계정으로 만든다. 퇴사·인수인계 때 앱과 데이터가 회사에 남아야 한다.
- 직원은 개인 구글 ID가 아니라 회사 도메인 계정으로 로그인한다.
- 저장소는 기본 private. 공개가 필요한 개인 앱만 public.

### 7. 사용자가 직접 해야 하는 일 (대신 못 함)

새 앱을 만들 때는 아래를 짧은 순서 목록으로 안내한다.
1. Firebase 콘솔에서 프로젝트 만들기 → 웹 앱 추가 → 설정값 복사해서 붙여 넣어 주기
2. Authentication → 로그인 방법 → Google 켜기, 승인된 도메인에 Netlify 주소 추가
3. Netlify에서 환경변수 추가 → "Contains secret values" 체크
4. GitHub 저장소 Settings → Secrets에 Actions용 키 넣기

---

## B. 기존 앱 점검

저장소를 받아 아래 표를 채워 결과로 보여 준다. **잘 돌아가는 앱을 표준에 맞추려고 갈아엎지 않는다.** 특히 호스팅 주소를 바꾸면 쓰던 사람들이 헤맨다.

| # | 점검 | 확인 방법 | 기준 |
|---|---|---|---|
| 1 | 코드에 키가 박혀 있나 | 위 git grep 패턴 | 0건 |
| 2 | 키는 어디에 있나 | 스크립트 속성 / Netlify 환경변수 / GitHub Secrets | 셋 중 하나면 통과 |
| 3 | 화면 코드가 키를 직접 쓰나 | fetch에 key= 가 있는지 | 서버 쪽(Functions/Apps Script)만 |
| 4 | 데이터가 저장소에 섞여 있나 | 사용자 데이터·매매 기록·진도 JSON이 git에 커밋되는지 | 생성된 정적 자료(음성·그림)는 허용, 계속 바뀌는 기록은 DB로 |
| 5 | 누가 무엇을 바꿀 수 있나 | 서버 함수별로 비밀번호·로그인 확인 여부 | 삭제·관리 기능은 반드시 보호. 사람별 데이터 권한이 필요하면 Firebase |
| 6 | 실수 복구 장치 | 백업, 동시 저장 잠금 | 덮어쓰기 가능한 데이터는 백업 있어야 함 |
| 7 | AI 호출 한도 | 하루 한도 설정 | 있어야 함 |
| 8 | 배포 전 자동 점검 | dev→main 게이트 | 있어야 함, 0단계 키 점검 포함 |
| 9 | 저장소 공개 여부 | public/private | public이면 1·4번을 더 엄격히 |
| 10 | 업무 앱 계정 | 개인 계정인가 | 업무 앱은 회사 계정으로 이전 계획 |

점검 결과는 ✅ 통과 / ⚠️ 판단 필요 / ❌ 고칠 것 으로 나누고, ⚠️는 왜 판단이 필요한지(예: 로그인을 붙이면 사용이 어려워짐) 한 줄로 쓴다. ❌ 중 바로 고쳐도 안전한 것만 dev에 올려 점검 게이트로 확인한다. Apps Script 코드를 바꾸면 사용자가 스크립트 편집기에 붙여 넣고 "새 배포"를 해야 실제로 반영된다는 점을 안내하고, 화면을 먼저 바꾼 뒤 서버를 바꾸는 순서로 해서 중간에 앱이 깨지지 않게 한다.

---

## 참고: 입트영 점검 결과 (2026-12-16, 이 스킬 첫 테스트)

- ✅ 키 노출 0건, Gemini 키는 스크립트 속성, AI 하루 300회 한도, 삭제·회원 목록은 관리자 비밀번호, 저장 잠금, 주차 백업 15개, dev→main 자동 점검
- ✅ 0단계 키 노출 점검을 release.yml에 추가 (v270, 통과 후 main 반영)
- ⚠️ 닉네임만 알면 다른 사람 진도를 덮어쓸 수 있음 — 스터디 멤버가 기기에 익숙하지 않아 로그인은 붙이지 않음
- ⚠️ 주차 지문은 누구나 새로 등록·덮어쓰기 가능 — 멤버 등록 기능이라 의도된 것, 백업 15개로 복구 가능
- 유지: GitHub Pages 주소 그대로 (멤버들이 쓰는 링크를 바꾸지 않음)
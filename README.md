# autotrade — 국내주식 자동매매 봇 (한국투자증권 Open API)

코드만 두는 공개 저장소. 키와 매매 기록은 여기에 없다.

| 무엇 | 어디 |
|---|---|
| 봇 코드 (bot·planner·shadow·market·premarket·weekend·ask·firestore_sync·save_records) | 이 저장소 |
| 매매 기록·상태·계획(plan.json)·검토 카드 | 비공개 저장소 autotrade-data |
| 키 (한투·Firebase·기록 저장소 토큰) | 이 저장소의 GitHub Secrets |
| 휴대폰 화면 | junkim10293847/trade (GitHub Pages) |
| 학습 데이터 | Firebase (johnpark-trade) |

실행: GitHub Actions가 평일 장중 10분마다 trade.yml 을 돌린다. 실행 때 autotrade-data 를 받아 기록을 읽고, 끝나면 save_records.py 로 거기에 저장한다.

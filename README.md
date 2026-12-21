# 쌀먹 레이더 (Ssalmeok Radar)

> **오늘의 쌀먹 레이더 (Dark Radar HUD)** + **응모 노트 (Paper Ticket Notebook)** + **60개 원천 클라우드 자동 수집·검증 파이프라인**

## 고정 라이브 URL (GitHub Pages · 무인 자동 갱신)
- **앱 주소:** https://hyeok127.github.io/ssalmeok-radar/
- **실시간 JSON 피드:** https://hyeok127.github.io/ssalmeok-radar/data.json
- **자동 갱신 스케줄 (GitHub Actions):** 매일 **08:30 / 10:30 / 18:00 KST** 자동 60개 원천 스캔 & 재배포 (맥북이 꺼져 있어도 동작)
- 아이폰 Safari / 안드로이드 Chrome에서 **홈 화면에 추가**하면 PWA 앱처럼 실행되며, 응모 완료 스탬프와 응모 노트 티켓은 기기 `localStorage`에 안전하게 유지됩니다.

## 로컬 풀스택 서버 실행 (선택)
```bash
./run.sh
# http://127.0.0.1:8787
```

## 검색 API 키 확장 (선택)
기본적으로 **58개 무키 원천**만으로 즉시 동작합니다. GitHub Repository **Settings → Secrets and variables → Actions**에 아래 키를 추가하면 네이버(25,000회/일)·카카오 다이렉트 폼 탐색도 자동 활성화됩니다:
- `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET`
- `KAKAO_REST_API_KEY`

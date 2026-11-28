# 내 자산 (개인 시세·포트폴리오 웹앱)

- **시세 탭**: 나스닥100, S&P500, 다우, 코스피, 코스닥, VIX, 금, WTI, 비트코인, 원/달러, 달러인덱스, 미국채 2년·10년 — 1일/1주/1년 그래프
- **내 자산 탭**: 계좌 합산 포트폴리오, 자산군·국내/해외·계좌별 비중, CMA/RP 일별 이자

## 보유 종목 자동 시세
`app/data/portfolio.json`(보유 내역, 공개)에 있는 종목과 `watchlist.json`(관심 종목 탭 그룹)의 종목을 조회함. 계좌번호 등 민감정보는 넣지 않음. 메모는 각 기기에만 저장.

## 구조
- `app/` — 정적 웹앱(PWA). 보유 내역은 `app/data/portfolio.json`에서 불러오고, 기기에서 고친 내용과 메모는 localStorage에 저장
- `scripts/fetch_heat.py` — 시세 탭 히트맵: S&P 500 전 종목 + 코스피 시총 상위 200(시총 크기 트리맵), `data/heat.json`
- `heatmap.json` — 코스피 목록을 못 받을 때 쓰는 예비 종목 목록
- `app/data/history.json` — 일별 총자산 기록(워크플로가 매일 1회 커밋)
- `scripts/fetch_market.py` — Yahoo Finance(yfinance)에서 받아 `data/market.json`(요약)과 `data/h/<종목>.json`(일봉 10년·주봉·월봉·년봉 전체) 생성
- `.github/workflows/market.yml` — 15분마다 데이터 갱신 후 GitHub Pages 배포

## 설정
Settings → Pages → Source를 **GitHub Actions**로 지정.

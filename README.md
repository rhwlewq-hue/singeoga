# 신저가 레이더

국토교통부 아파트 매매 실거래가에서, 직전 5년의 모든 거래보다 싸게 팔린 거래를 찾아 보여주는 웹페이지입니다.
GitHub이 매일 아침 6시 37분쯤 자동으로 수집하고 페이지를 갱신합니다.

## 처음 설정 (한 번만)

1. **인증키**: [아파트 매매 실거래가 상세 자료](https://www.data.go.kr/data/15126468/openapi.do)에서 활용신청을 하고 키를 받습니다.
2. **저장소**: GitHub에서 Public 저장소를 만들고 이 폴더의 파일을 모두 올립니다. `.github` 폴더도 꼭 포함하세요.
3. **키 등록**: 저장소 Settings > Secrets and variables > Actions > New repository secret. 이름은 `DATA_GO_KR_KEY`, 값은 인증키.
   키는 페이지나 코드에 나오지 않습니다. 다른 파일에는 적지 마세요.
4. **페이지 켜기**: Settings > Pages > Source를 `GitHub Actions`로 바꿉니다.
5. **첫 수집**: Actions > 신저가 갱신 > Run workflow. 끝나면 `https://아이디.github.io/저장소이름/` 에서 열립니다.

`.github` 폴더가 안 보여 올리지 못했다면, 저장소에서 Add file > Create new file을 누르고 이름에
`.github/workflows/update.yml` 을 적은 뒤 같은 파일의 내용을 붙여 넣으세요.

## 지역 바꾸기

`regions.txt` 를 고치면 다음 갱신부터 반영됩니다. 처음 받는 지역은 5년 비교를 위해 73개월치를 받습니다.
하루 호출 한도에 닿으면 다음 날 이어서 받고, 다 받은 지역부터 페이지에 나옵니다.

## 파일

- `collect.py` 수집과 신저가 판정
- `site/index.html` 웹페이지
- `regions.txt` 수집할 지역, `region_codes.json` 지역코드표
- `raw/` 받은 거래(자동 생성)

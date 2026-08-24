# 수출입 금융 브릿지

중소기업과 개인사업자의 수출입 거래를 분석해 환리스크, 거래국 위험, 정책금융·보증보험, 신용장 점검 결과를 하나의 근거 기반 리포트로 제공하는 멀티에이전트 서비스입니다.

## 대회 소개

이 프로젝트는 **KB국민은행 제8회 Future Finance AI Challenge**의 현직자 제안 주제 중 **수출입 금융 지원 에이전트**를 선택해 만든 출품작입니다.

대회가 제시한 과제는 환율, 무역 통계, 국가별 경제지표를 분석해 중소기업과 개인사업자에게 다음 정보를 제공하는 것이었습니다.

- 외환 리스크 관리와 환헤지 전략
- 무역금융 및 외화 금융 정보
- 신용장, 수출입 보증·보험과 정책자금
- 거래 국가의 경제 상황과 교역 위험

수출입 금융 브릿지는 이 요구를 단순한 금융정보 챗봇이 아니라, 사용자의 거래 조건으로 정량 계산을 수행하고 적합한 제도를 필터링하는 실행형 에이전트로 풀었습니다.

## 서비스 소개

수출입 사업자는 환율, 국가 위험, 품목별 교역 흐름, 지원상품 자격요건과 신용장 조건을 서로 다른 기관과 문서에서 확인해야 합니다. 특히 소규모 사업자는 전문 인력과 분석 도구가 부족해 거래 판단이 경험에 의존하기 쉽습니다.

이 서비스는 자연어 또는 폼으로 거래 정보를 받은 뒤 LLM 오케스트레이터가 필요한 전문 도구를 선택합니다. 각 도구는 계산 결과, 판정 근거, 공식 출처와 fallback 여부를 구조화해 반환하고, 오케스트레이터는 이를 하나의 리포트로 종합합니다.

### 주요 사용자 흐름

1. 수출·수입 방향, 상대국, 품목, 금액, 통화, 결제일과 결제조건을 입력합니다.
2. 입력이 부족하면 오케스트레이터가 필요한 내용을 추가로 질문합니다.
3. 서로 독립적인 환리스크·국가·신용장 분석을 병렬로 실행합니다.
4. 국가 분석 결과까지 필요한 정책상품 매칭은 선행 결과를 받은 뒤 실행합니다.
5. 핵심 위험, 수치, 추천 근거, 데이터 출처와 한계를 하나의 리포트로 제공합니다.

### 핵심 분석 기능

- **환리스크**: EWMA 변동성, 몬테카를로·히스토리컬 부트스트랩, VaR·ES, CIP 비교 선물환과 손실한도 기반 최소 헤지비율
- **국가·시장**: 거시지표, 환율 변동성, 품목별 교역통계와 회수여건을 결합한 A~D 위험등급 및 model card
- **정책상품**: 사업자 유형, 거래방향, 업종, 금액과 수출실적 조건을 이용한 정책자금·보증보험 자격 필터링
- **신용장**: MT700 주요 필드 추출, 선적일·유효기일 논리와 주의조건의 규칙 기반 1차 점검
- **은행형 통제**: 개인정보 가명처리, 역할·scope·처리목적 권한, 암호화 세션, 감사 해시체인, 속도 제한과 멱등성

LLM을 사용할 수 없는 개발 환경에서는 명시적인 규칙 기반 fallback으로 전환할 수 있습니다. 운영모드에서는 필수 보안 설정과 LLM 연결이 없으면 시작하지 않도록 fail-closed로 구성했습니다.

## 빠른 실행

```powershell
python -m pip install -r requirements.txt
python server.py --host 127.0.0.1 --port 8000
```

`http://127.0.0.1:8000`에서 화면을 열 수 있다. `.env`에 설정된 OpenAI/Anthropic, ECOS, 공공데이터포털, Comtrade 키를 자동으로 읽으며 키 값은 응답이나 감사 로그에 기록하지 않는다.

## 에이전트 실행 구조

- `orchestrator.py`: 대화 상태, LLM tool calling, 추가 질문, 동적 도구 선택과 결과 종합
- `workflow.py`: LangGraph StateGraph와 LLM 장애 시 명시적 fallback
- `fx_agent.py`: ECOS 환율·기준금리, 미 재무부 USD 3개월 금리, EWMA, Monte Carlo, VaR, CIP, 헤지비율
- `country_agent.py`: World Bank, UN Comtrade, 공공데이터포털 KOTRA 국가정보 기반 국가·시장 위험 평가
- `product_agent.py`: 공식 출처 기반 정책자금·보증보험 자격 필터
- `lc_agent.py`: MT700 주요 필드와 주의조건 점검
- `server.py`: FastAPI/ASGI API, 인증, 제한, 멱등성, 비동기 작업

독립적인 환리스크·국가·신용장 도구는 병렬 실행하고, 국가등급을 사용하는 상품 매칭은 필요한 결과를 받은 뒤 실행한다. LLM에 보내기 전 개인정보 패턴을 HMAC 토큰으로 가명처리한다.

## 데이터 연결 상태

- ECOS: USD·EUR·JPY·CNY 원화환율, 한국은행 기준금리
- U.S. Treasury: USD 거래의 최신 3개월 국채 수익률(CIP 비교 입력)
- World Bank: GDP 성장률, 물가, 경상수지, 외환보유액, 공식환율
- UN Comtrade: 한국과 상대국의 HS 품목별 교역통계
- 공공데이터포털 KOTRA 국가정보: 국가별 시장·경제 정보. 제출본에는 키를 포함하지 않으며 `DATA_GO_KR_API_KEY`를 입력하면 자동 활성화
- 정책상품: 중소벤처기업부·중진공, 소진공, 한국무역보험공사 공식 안내 기반 카탈로그

공공데이터포털 활용신청이 승인된 뒤 `.env`에 일반 인증키를 입력하면 별도 코드 변경 없이 KOTRA 국가정보 조회가 시작된다.

```dotenv
DATA_GO_KR_API_KEY=발급받은_일반인증키
```

키가 비어 있는 제출 환경에서는 상태를 `key-ready`로 표시하고 나머지 데이터 소스로 분석을 계속한다. 키가 있으면 `scripts/verify_integrations.py --skip-llm`로 실제 응답과 레코드 수를 확인할 수 있다.

외부 조회 실패는 내장 기준값으로 전환하고 `data_mode`, `fetch_errors`, `sources`에 표시한다. 시장금리를 지원하지 않는 통화나 조회 실패 시 사용하는 참조값은 실데이터와 구분한다.

USD 금리는 미 재무부 일별 명목 수익률 곡선의 3개월 값을 사용한다. EUR·JPY·CNY 또는 조회 실패 시에는 통화별 참조값을 사용하며 `rate_source`, `rate_notice`에 구분한다. 계산된 선물환은 은행 제시가격이 아니라 금리평가식(CIP) 비교값이다.

국가 위험점수는 통계적 부도확률 모형이 아닌 전문가 휴리스틱이다. 응답의 `model_card`에 버전, 가중치, 등급구간, 구성요소별 기여도, 사용 금지 범위를 공개한다. 신용장 검토 역시 규칙 기반 1차 안내이며 원본 서류심사를 대체하지 않는다.

## 은행 운영모드

운영모드는 필수 보안 설정이 하나라도 없으면 시작하지 않는다.

```dotenv
BANK_ENV=production
BANK_AUTH_REQUIRED=true
BANK_API_TOKEN=32자-이상-접근토큰
SESSION_ENCRYPTION_KEY=32자-이상-세션암호키
AUDIT_HMAC_KEY=32자-이상-감사서명키
PII_TOKEN_KEY=32자-이상-별도-가명처리키
REDIS_PASSWORD=충분히-긴-Redis-비밀번호
REDIS_URL=redis://:비밀번호@127.0.0.1:6379/0
REQUIRE_LLM=true
WEB_WORKERS=4
```

API 요청에는 다음 헤더를 사용한다.

```http
Authorization: Bearer <token>
X-Request-Purpose: risk_review
X-Request-ID: caller-generated-id
Idempotency-Key: unique-operation-id
```

처리 목적은 `customer_support`, `risk_review`, `product_advice`, `document_review`, `demo`만 허용한다. 역할·scope·목적 정책은 [policy.py](trade_finance/policy.py)에 있고 미등록 도구는 기본 거부한다.

## 대규모 병렬 처리

- FastAPI/uvicorn 다중 ASGI 워커와 전역 동시성 제한
- Redis 공유 세션, 세션별 분산 잠금, 공유 속도 제한과 암호화 멱등 응답
- bounded 비동기 작업 큐: `POST /api/jobs/analyze`, `GET /api/jobs/{id}`
- 요청 크기·시간 제한, 사용자별 속도 제한, 외부 API 장애 격리
- 다중 워커별 HMAC 감사 spool과 중앙 SIEM 수집 전제

로컬 컨테이너 검증은 `.env`의 운영 비밀값을 설정한 뒤 실행한다.

```powershell
docker compose up --build
```

운영 배포에서는 `deploy/nginx.conf`를 참고해 TLS/WAF/API Gateway 뒤에 앱을 두고 Redis를 외부에 공개하지 않는다.

## API

- `GET /api/health`: LLM, 데이터 소스, 은행 통제 상태
- `GET /api/metrics`: 권한이 있는 사용자만 집계 지표 조회
- `POST /api/analyze`: 폼 거래 전체 분석
- `POST /api/chat`: 자연어 후속 대화
- `POST /api/reset`: 소유 세션 삭제
- `POST /api/jobs/analyze`: 오래 걸리는 분석 비동기 제출
- `GET /api/jobs/{job_id}`: 소유 작업 상태 조회

## 검증

```powershell
python -m unittest discover -s tests -v
python scripts/load_test.py --url http://127.0.0.1:8000 --requests 100 --concurrency 20
python scripts/verify_integrations.py
PowerShell -ExecutionPolicy Bypass -File scripts/build_code_zip.ps1
```

테스트는 개인정보 가명처리, 프롬프트 공격 차단, 도구 권한, 속도 제한, 암호화 세션, 사용자 격리, 감사 체인 변조 탐지, 보안 헤더와 API 멱등성을 포함한다. 자세한 운영 통제와 한계는 [SECURITY.md](SECURITY.md), 실행 흐름은 [BANK_ARCHITECTURE.md](BANK_ARCHITECTURE.md)를 참고한다.

최종 프론트엔드는 `agent_app.html` 하나이며 `server.py`가 이를 제공한다. 패키징 스크립트는 실제 `.env`, 감사로그, 캐시, 테스트 부산물을 제외한다.

## 라이선스

이 프로젝트는 [MIT License](LICENSE)로 공개합니다.

# Config

Spring Cloud Config 서버(`config-service`, 포트 8888)입니다. 각 서비스의 설정(yml)을 통합 관리하여 제공합니다.

- `native` 프로파일(파일 저장소)로 동작하며, `src/main/resources/application.yml` 의 `spring.cloud.config.server.native.search-locations`(기본 `file:./config`, 실행 디렉토리 기준) 위치의 yml 을 제공합니다.
- 서비스 설정 파일 원본은 프로젝트 루트의 `/config` 디렉토리입니다. (`application.yml` 공통 설정, `<서비스명>.yml`, 테스트용 `<서비스명>-test.yml`)
  이 디렉토리의 `config/` 는 Config 서버를 `backend/config` 에서 실행할 때 사용하는 사본이므로, 루트 `/config` 를 수정한 경우 함께 맞춰야 합니다.
- Docker 이미지는 작업 디렉토리 `/usr/app` 기준 `./config`(= `/usr/app/config`)를 읽으며, `docker-compose/app/docker-compose.yml` 은 `${HOME}/workspace.edu/egovframe-msa-edu/config` 를 이 경로에 마운트합니다.
- RabbitMQ(`rabbitmq.hostname`, 기본 localhost:5672)를 사용합니다.

## 참고
각 서비스는 `bootstrap.yml` 의 `spring.cloud.config.uri`(기본 http://localhost:8888)로 이 설정을 참조합니다.

## 자격증명 환경 변수 오버라이드
DB·Eureka 접속 자격증명은 설정 파일에 평문으로 두지 않고 환경 변수로 주입할 수 있습니다.
값을 지정하지 않으면 기존 로컬 개발용 기본값(`msaportal`, `admin`)이 그대로 사용되므로 기존 구동 방식에는 영향이 없습니다.

| 환경 변수 | 적용 대상 | 기본값 |
|---|---|---|
| `DB_USERNAME` | 각 서비스 datasource/r2dbc 사용자 | `msaportal` |
| `DB_PASSWORD` | 각 서비스 datasource/r2dbc 비밀번호 | `msaportal` |
| `EUREKA_USERNAME` | Eureka 클라이언트 접속 사용자 | `admin` |
| `EUREKA_PASSWORD` | Eureka 클라이언트 접속 비밀번호 | `admin` |

위 변수는 루트 `/config` 의 yml(`application.yml`, `<서비스명>.yml`)에서 `${DB_USERNAME:msaportal}` 형식으로 참조합니다.
`EUREKA_USERNAME`/`EUREKA_PASSWORD` 는 클라이언트 측 값이며, Eureka 서버 계정은 `backend/discovery/src/main/resources/application.yml` 의 `spring.security.user`(기본 admin / admin)에 있으므로 함께 변경해야 합니다.

운영 환경에서는 컨테이너/배포 환경 변수로 위 값을 주입하여 평문 자격증명 노출을 피하는 것을 권장합니다.

## JWT 서명 비밀키 (필수)

`TOKEN_SECRET`은 기본값이 없습니다. Config 서버와 JWT를 발급·검증하는 모든 서비스에 같은 값을 환경 변수로 주입해야 합니다. 미설정 시 `${TOKEN_SECRET}`을 해석할 수 없어 해당 설정을 사용하는 서비스의 시작이 실패합니다. DB·Eureka의 로컬 기본값과는 별개입니다.

| 환경 변수 | 적용 대상 | 기본값 |
|---|---|---|
| `TOKEN_SECRET` | Config 서버 및 JWT 발급·검증 서비스의 `token.secret` | 없음 (필수) |

로컬 실행 전 충분히 긴 임의 값을 생성해 현재 셸에만 설정합니다. 같은 값을 다른 서비스 실행 환경에도 안전하게 전달합니다.

```sh
export TOKEN_SECRET="$(openssl rand -base64 48)"
```

Compose 사용 시 Config 서버와 소비 서비스 각각의 `environment`에 `TOKEN_SECRET: ${TOKEN_SECRET:?TOKEN_SECRET must be set}`을 지정합니다. 기존 예제의 `TOKEN_SECRET: egovframe` 값도 생성한 동일 값으로 대체해야 합니다. Kubernetes에서는 별도로 생성한 Secret의 동일 key를 각 Deployment의 `env.valueFrom.secretKeyRef`로 주입합니다. 실제 비밀키를 YAML·버전 관리 파일·로그에 기록하지 않습니다.

기존 공개 기본값으로 발급한 토큰은 신뢰하지 말고 배포 시 키를 교체합니다. 모든 발급·검증 서비스를 함께 갱신하고, 기존 로그인·refresh 토큰을 폐기한 뒤 재로그인합니다. 테스트 전용 설정의 리터럴은 운영 키로 사용하지 않으며 이 변경에서는 유지합니다.

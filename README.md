# KETI Annotation Tool (annotation-tool)

Multi-frame 누적 LiDAR 데이터의 자동 생성 레이블(pseudo-label)을 검수·정제하고,
데이터셋 관리부터 학습 데이터 export까지 담당하는 **웹 기반 어노테이션 플랫폼**임

[Xtreme1](https://github.com/xtreme1-io/xtreme1) v0.9.1을 기반으로,
[annotation-model](https://github.com/Canlab-KADIF/annotation-model) 연동 배치 자동 라벨링(멀티프레임 tracking 지원),
ROS perception 데이터 import, 원본+어노테이션 통합 export 기능 등을 추가함

> 업스트림 Xtreme1의 일반 기능(이미지 어노테이션, 온톨로지, 데이터 큐레이션 등)은
> [Xtreme1 공식 문서](https://docs.xtreme1.io/) 참고
> 본 문서는 KETI 커스터마이징 내용과 설치·실행 방법을 중심으로 작성됨

---

## 1. 개요

<p align="center">
  <img src="docs/images/keti/autolabeling-pipeline.png" style="max-width:100%" alt="Annotation tool based labeling automation architecture">
</p>

레이블링 자동화 기술은 세 단계로 구성되며, 본 레포는 **2단계**를 담당함

| 단계 | 내용 | 담당 |
|---|---|---|
| **1. 4D scene 기반 레이블링 자동화** | 다양한 비정상 상황 데이터를 입력으로 pseudo-label 자동 생성 | [annotation-model](https://github.com/Canlab-KADIF/annotation-model) (MS3D 기반) |
| **2. Annotation tool 기반 레이블링 데이터 정제** | 자동 생성된 레이블을 annotation tool에서 검수·수정 | **본 레포 (annotation-tool)** |
| **3. 정제된 레이블링 데이터 기반 AI 인지 모델 학습** | 정제 데이터로 3D 인지 모델 학습 | [annotation-model](https://github.com/Canlab-KADIF/annotation-model)의 train.py (OpenPCDet) |

1단계 **4D scene 기반 레이블링 자동화**는 아래 파이프라인으로 수행됨 (상세는 [annotation-model](https://github.com/Canlab-KADIF/annotation-model) README 참조)

```mermaid
flowchart LR
    A["Multi-frame 누적<br/>포인트클라우드"] --> B["다수의 인지 모델<br/>객체 탐지 (앙상블)"]
    B --> C["최적 후보 선정<br/>필터 (KBF)"]
    C --> D["Multi-frame 기반<br/>객체 tracking"]
    D --> E["멀티뷰 합성 데이터 복원<br/>4D scene 재구성"]
    E --> F["최적 후보 선정 필터 (2차)<br/>최종 pseudo-label"]
    F --> G["annotation-tool<br/>검수·정제 (본 레포)"]
```

---

## 2. 전체 시스템에서의 위치

<p align="center">
  <img src="docs/images/keti/overall-system-architecture.png" style="max-width:100%" alt="AI Auto-labeling system in the overall AD data framework">
</p>

본 레포지토리는 자율주행 SW 성능 개선 체계(ADS 데이터 로깅 → 원인 분석 → 데이터 클라우드 →
**AI Auto-labeling** → AD SW 학습 / 시나리오 재구성) 중 KETI가 담당하는
**Perception AI Auto-labeling System** 에서
자동 생성된 레이블의 **검수·정제와 데이터셋 관리**를 담당함

| 서브시스템 | 역할 |
|---|---|
| ADS / Data Logging System | 자율주행 중 트리거(Take Over, MRM/MRC, Sensor/Actuation Failure) 발생 시 주행 클립 패키징 — `.bag` + triggering tag |
| Cause Analysis System | 비정상주행 원인(인지/판단/계획/제어 오류) 분석, 표준 기반 비정상주행 정의·원인 분류 |
| Data Cloud / Search System | 주행 데이터 관리·검색, 유사 주행 데이터 탐색 |
| **Perception AI Auto-labeling System** | 멀티뷰 합성 → 4D scene 재구성 → 4D scene 기반 자동 라벨링 → 학습 데이터셋 생성 |
| Scenario Reconstruction System | 도로/환경/도로 사용자 재구성 및 주행 시나리오 생성, 시뮬레이션 기반 검증 |
| AD SW / Evaluation System | 개선된 인지 모델 학습·패키징·OTA 업데이트, KPI 기반 성능 평가 |

---

## 3. 시스템 아키텍처

<p align="center">
  <img src="docs/images/keti/system-architecture.png" style="max-width:100%" alt="annotation-tool service architecture">
</p>

| 서비스 | 호스트&nbsp;포트 | 내부&nbsp;포트 | 설명 |
|---|---|---|---|
| nginx | **8190** | 80 | 웹 진입점 (프론트 정적 파일 + `/api`, `/minio` 프록시) |
| frontend | 8291 | 80 | 정적 파일 서버 (`main`, `pc-tool` 빌드 결과) |
| backend | 8290 | 8080 | Spring Boot API 서버 |
| mysql | 8191 | 3306 | 메인 DB (`xtreme1`) |
| redis | 8192 | 6379 | 캐시 + 모델 런 메시지 큐(Redis Stream) |
| minio | 8193&nbsp;/&nbsp;8194 | 9000&nbsp;/&nbsp;9001 | 오브젝트 스토리지 (8194: 관리 콘솔) |
| phpmyadmin | 8195 | 80 | DB 관리 UI *(KETI 추가)* |
| pcd-tools | 8295 | 5000 | 포인트클라우드 변환/렌더링/결과 평가 |
| point-cloud-object-detection | 8293 | 5000 | **자동 라벨링 모델 서버** ([annotation-model](https://github.com/Canlab-KADIF/annotation-model), GPU 필요, `model` profile) |

모든 서비스는 `TZ: Asia/Seoul` 로 동작함

---

## 4. 설치 및 실행

### 4.1 사전 요구사항

- Docker Engine 20.10+ / Docker Compose Plugin 2.0+
- (자동 라벨링 사용 시) NVIDIA GPU + [NVIDIA CUDA Driver](https://docs.nvidia.com/cuda/cuda-installation-guide-linux/index.html) + [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/index.html)
  — `/etc/docker/daemon.json` 에 `"default-runtime": "nvidia"` 설정 필요

### 4.2 이미지 빌드

backend / frontend 는 로컬에서 빌드한 이미지를 사용함 (`pull_policy: never`)

```bash
# 백엔드 (xtreme1-backend:latest 생성)
cd backend && ./build_clean.sh && cd ..

# 프론트엔드 (xtreme1-frontend:latest 생성)
cd frontend && ./build_clean.sh && cd ..
```

`docker-compose.yml` 의 frontend 서비스가 참조하는 이미지 이름과 빌드 태그가 다를 경우
`docker tag` 로 맞추거나 compose 파일의 `image:` 수정 필요

자동 라벨링 모델 서버 이미지는 [annotation-model](https://github.com/Canlab-KADIF/annotation-model)에서 별도로 준비함
(`docker-compose.yml` 의 `point-cloud-object-detection` 서비스에서 이미지명과 entrypoint를 환경에 맞게 지정)

### 4.3 실행

```bash
# 기본 서비스 실행 (모델 서버 제외)
docker compose up -d

# 자동 라벨링 모델 서버 포함 실행 (GPU 필요)
docker compose --profile model up -d

# 중지 (데이터 볼륨 유지)
docker compose down

# ⚠ 볼륨 포함 전체 삭제 (MySQL/Redis/MinIO 데이터 모두 삭제)
docker compose down -v
```

### 4.4 접속

| URL | 설명 |
|---|---|
| http://localhost:8190 | 메인 웹 (Chrome 권장) |
| http://localhost:8194 | MinIO 콘솔 |
| http://localhost:8195 | phpMyAdmin |

계정은 최초 접속 후 회원가입으로 생성 (`auth.register.enabled: true`)

---

## 5. 자동 라벨링 동작 방식 (annotation-model 연동)

모델 런(자동 라벨링) 요청부터 결과 반영까지의 흐름은 다음과 같음

```mermaid
flowchart LR
    A["main UI<br/>모델 런 실행<br/><i>POST /api/model/modelRun</i>"] --> B["backend<br/>전체 프레임 배치 구성<br/><i>ModelUseCase</i>"]
    B --> C["Redis Stream 발행<br/><i>model:dataset:modelRun</i>"]
    C --> D["backend 컨슈머<br/>일괄 HTTP 요청<br/><i>PointCloudDetectionModelMessageHandler</i>"]
    D --> E["annotation-model (GPU)<br/>MS3D 파이프라인 실행<br/><i>POST /pointCloud/recognition</i>"]
    E --> F["결과 변환·저장<br/><i>ModelResultConverter</i>"]
    F --> G["main UI<br/>5초 주기 상태 폴링<br/>완료 시 검수"]
```

1. main UI에서 모델 런 실행 → `POST /api/model/modelRun`
2. backend가 `model_run_record` 생성(STARTED) 후, 데이터셋의 **전체 프레임**을
   프레임 번호순으로 정렬하여 한 번에 배치 구성, Redis Stream(`ai:basic:xtreme1:model:dataset:modelRun`)에 JSON 배열로 발행
3. 배치 컨슈머가 전체 프레임을 모델 서버에 일괄 HTTP 요청(RUNNING) —
   요청/응답 포맷은 [annotation-model README의 API 명세](https://github.com/Canlab-KADIF/annotation-model#5-annotation-tool-xtreme1-연동-구조) 참조
4. annotation-model이 멀티프레임 탐지 → tracking → 복원/재구성 수행 후 track ID 포함 3D Box 결과 반환
5. `ModelResultConverter`가 결과를 Xtreme1 어노테이션 포맷으로 변환(클래스명 정규화, confidence 필터)하여
   `model_dataset_result` 저장 (SAVING → 진행률 갱신 → SUCCESS)
6. main UI가 5초 주기로 상태 폴링, 완료 시 결과 확인·검수

### 모델 런 상태 (`model_run_record.status`)

| 상태 | 의미 |
|---|---|
| `STARTED` | 런 생성됨 |
| `RUNNING` | 모델 서버에서 추론 수행 중 |
| `SAVING` | 결과 수신 후 DB 저장 중 *(KETI 추가 상태, 진행률 표시)* |
| `SUCCESS` / `SUCCESS_WITH_ERROR` / `FAILURE` | 완료 / 일부 실패 / 실패 |

### 핵심 특징

- **전체 데이터셋 배치 전송** — 업스트림은 프레임 단위로 개별 요청했으나, 멀티프레임
  tracking을 위해 데이터셋 전체 프레임을 이름(프레임 번호) 순으로 정렬하여 한 번에 전달함
- **track ID 보존** — 모델 서버가 반환하는 `trackId`/`trackName`을 그대로 어노테이션
  객체에 저장하여 프레임 간 동일 객체 추적 가능
- **요청에 `sensorMetaUrl` 포함** — 업로드 데이터의 `meta_data/` 디렉토리(센서 메타 정보)를
  모델 서버에 함께 전달함

---

## 6. 데이터 업로드 / Export

### 6.1 업로드 zip 구조 (LiDAR Fusion)

```
dataset.zip
├── lidar_point_cloud_0/      # 포인트클라우드 (.pcd)
├── camera_image_0..N/        # 카메라 이미지
├── camera_config/            # 카메라 캘리브레이션
├── meta_data/                # 센서 메타 정보 (KETI 추가, 모델 서버로 전달)
├── result/                   # (선택) 기존 어노테이션 결과 → sourceType=MODEL 로 import
└── perception/               # (선택) ROS perception 결과 → sourceType=ROS 로 import (KETI 추가)
```

어노테이션 객체는 출처(`source_type`)별로 구분되어 저장됨:
`DATA_FLOW`(수동 작업) / `IMPORTED` / `MODEL`(자동 라벨링) / **`ROS`(KETI 추가)**

### 6.2 Export

| 기능 | 엔드포인트 | 설명 |
|---|---|---|
| 어노테이션 결과 export | `GET /api/data/export` | 원본 데이터 + 어노테이션 결과를 **tar**로 아카이빙 후 다운로드, 결과 JSON은 `result/{GROUND_TRUTH\|MODEL\|ROS}/` 로 **출처별 분리 저장** |
| 원본 ZIP 다운로드 | `GET /api/data/downloadOriginalZip?datasetId={id}` | 업로드 당시 원본 zip의 MinIO presigned URL 목록 반환 *(KETI 추가, UI의 `ORIGINAL_ZIP` export)* |

### 6.3 삭제 (hard delete)

데이터/데이터셋 삭제 시 업스트림의 soft delete(`is_deleted` 플래그) 대신 **DB 레코드와
MinIO 오브젝트를 완전히 삭제**하도록 변경함. 모델 런 기록(`model_run_record`),
모델 결과(`model_dataset_result`), export/upload 기록까지 함께 정리되며, **삭제 후 복구
불가능**하므로 주의 필요

---

## 7. 외부 시스템 연동 규격

통합 파이프라인에서 annotation-tool은 **API 기반 검색엔진**을 중심으로
비정상주행 원인분석·메타데이터 생성부와 아래 규격으로 연동됨

<p align="center">
  <img src="docs/images/keti/api-integration-pipeline.png" style="max-width:100%" alt="API based integrated pipeline with search engine and labeling automation">
</p>

> 연동 모듈(`api_manager.py`) 기반 통합 파이프라인 예시

### 7.1 데이터셋 단위 상태

각 구성 요소(annotation-tool 포함)는 데이터셋 단위로 아래 상태를 가짐

| 상태 | 의미 |
|---|---|
| ⚪ `Not Started` | 처리 시작 전 |
| 🟡 `Processing` | 처리 중 (자동 라벨링 수행 등) |
| 🟢 `Not Verified` | 처리 완료, 검수 전 |
| 🔵 `Verified` | 검수 완료 |
| 🔴 `Error` | 처리 실패 |

### 7.2 연동 API

| API | 방향 | 설명 |
|---|---|---|
| `POST /api/notifications/dataset-ready` | 검색엔진 → annotation-tool | 신규 데이터셋 준비 알림 (예: `20250314_121843_KETI01` — `_meta.json`, `_raw.bag`, `_route.json`, `_thumbnail.jpg`, `_video_clip.mp4` 포함) |
| `POST /api/notifications/labelling-complete` | 검색엔진 → 원인분석 | 라벨링 완료 알림 |
| `POST /api/notifications/cause-analysis-complete` | 검색엔진 → 메타데이터 생성부 | 원인분석 완료 알림 |
| `POST /autolabelling/status/update` | 각 구성요소 → 검색엔진 | 처리 상태 보고 |

상태 보고 예시:

```bash
curl -X POST "http://<검색엔진 주소>/autolabelling/status/update" \
  -H "Content-Type: application/json" \
  -d '{
    "who":    "AutoLabeling",             # 보고 주체 (오토라벨링, 원인분석, ...)
    "data":   "20250306_161321_KETI01",   # 대상 데이터셋 ID
    "status": "Processing"                # Processing | Not Verified | Verified | Error
  }'
```

### 7.3 연동 결과 확인 (검증 예시)

검색엔진 UI의 데이터셋 카드에는 구성 요소별(검색엔진 / annotation-tool / 원인분석 /
메타데이터 생성부) 처리 상태가 표시됨. 각 단계가 상태를 보고할 때마다 카드가 갱신되어,
자동 라벨링·원인분석·메타데이터 생성이 모두 완료되면 카드 상태가
`Pending → Success`, `Processing → Verified` 로 전환됨

---

## 8. 개발 가이드

### 8.1 Backend (Spring Boot 2.6.6 / Java 11)

- 진입점: [backend/src/main/java/ai/basic/x1/adapter/Application.java](backend/src/main/java/ai/basic/x1/adapter/Application.java)
- 주요 스택: MyBatis-Plus, Spring Security(JWT), Spring Data Redis, MinIO SDK
- 설정: [backend/src/main/resources/application.yml](backend/src/main/resources/application.yml)
  — 컨테이너에 volume 마운트되므로 **수정 후 컨테이너 재시작만으로 반영됨** (이미지 재빌드 불필요)
- 아키텍처 설명: [backend/README.md](backend/README.md) 참고

### 8.2 Frontend (Vue 3 + TypeScript + Vite)

```bash
# main (관리 웹) — dev 서버 :3100, /api → localhost:8190 프록시
cd frontend/main && yarn install && yarn dev

# pc-tool (3D 어노테이션 에디터) — dev 서버 :3200
cd frontend/pc-tool && npm install --legacy-peer-deps && npm run dev
```

- dev 모드에서 main → pc-tool 이동 시 `http://localhost:3200/tool/pc` 로 연결됨
- 프록시 대상은 `frontend/main/.env.development`, `frontend/pc-tool/vite.config.ts` 에서 변경

### 8.3 DB 스키마 변경 시

`deploy/mysql/migration/*.sql` 은 **MySQL 컨테이너 최초 기동 시에만** 실행됨
스키마 변경 시 기존 볼륨에는 자동 반영되지 않으므로, phpMyAdmin(8195)에서 수동
`ALTER` 하거나 볼륨 초기화(`docker compose down -v`, 데이터 소실 주의) 필요

---

## 9. 디렉토리 구조

```
annotation-tool/
├── backend/                  # Spring Boot 2.6 / Java 11 API 서버
│   ├── src/main/java/ai/basic/x1/
│   │   ├── adapter/          #   controller, job(모델 런 컨슈머), rpc(모델 서버 호출), dao, minio
│   │   ├── usecase/          #   비즈니스 로직 (업로드, export, 모델 런, 삭제 등)
│   │   ├── entity/           #   도메인 객체 / enum
│   │   └── util/             #   Constants, TarUtil 등
│   ├── src/main/resources/application.yml   # 설정 (컨테이너에 volume 마운트됨)
│   └── build_clean.sh        # 백엔드 도커 이미지 빌드 스크립트
├── frontend/
│   ├── main/                 # 메인 웹앱 (Vue 3 + Vite + Ant Design Vue)
│   │                         #   데이터셋/클래스/모델 런/사용자 관리
│   ├── pc-tool/              # 3D 포인트클라우드 어노테이션 에디터 (Vue 3 + three.js)
│   └── build_clean.sh        # 프론트 도커 이미지 빌드 스크립트
│   # ※ 업스트림의 image-tool / text-tool 은 본 포크에서 제거됨
├── deploy/
│   ├── nginx/conf.d/default.conf      # 라우팅 설정
│   └── mysql/migration/               # DB 초기화 SQL (V1: 스키마, V2: 초기 데이터)
├── docs/
└── docker-compose.yml
```

---

## 10. Upstream(Xtreme1) 대비 주요 변경 사항

| 영역 | 변경 내용 |
|---|---|
| **자동&nbsp;라벨링** | 데이터셋 전체 프레임 배치 모델 런(멀티프레임 tracking 지원), [annotation-model](https://github.com/Canlab-KADIF/annotation-model) 연동, track ID 포함 확장 응답 포맷, 결과 변환기(`ModelResultConverter`) 신규, `SAVING` 상태 추가, UI 5초 상태 폴링 |
| **데이터&nbsp;import** | ROS perception 결과 import (`sourceType=ROS`), `meta_data/` 디렉토리 지원, 업로드 기록에 `dataset_id` 연결 |
| **Export** | tar 아카이빙(기존 zip), 결과 JSON 출처별(`GROUND_TRUTH/MODEL/ROS`) 분리 저장, 원본 ZIP presigned URL 다운로드 API 신규 |
| **삭제** | soft delete → **hard delete** (DB + MinIO 완전 삭제, 관련 레코드 일괄 정리) |
| **DB&nbsp;스키마** | `data_annotation_object.source_type`에 `ROS`, `model_run_record.status`에 `SAVING`, `export_record`/`upload_record`에 `dataset_id` 컬럼 추가 |
| **인프라** | backend/frontend 로컬 빌드 이미지 사용, Dockerfile 최적화(레이어 캐싱), phpMyAdmin 추가, 전체 서비스 `TZ: Asia/Seoul`, 모델 서버를 [annotation-model](https://github.com/Canlab-KADIF/annotation-model) 커스텀 이미지로 교체 |
| **제거** | image-tool / text-tool 프론트엔드 제거 (LiDAR 어노테이션에 집중) |

세부 변경 이력은 `git log` 참고

---

## 11. 운영 시 주의사항

- **삭제는 복구 불가** — 모든 삭제가 hard delete로 동작하며 MinIO 원본까지 제거됨
- **DB 초기화 SQL 수정 방식** — 스키마 변경이 `V1__Create_tables.sql` 직접 수정으로
  이루어져 있어, 기존 DB 볼륨에는 자동 반영되지 않음 (8.3 참고)
- **배포 호스트 하드코딩** — `ExportUseCase.java` 의 presigned URL 내부 접근 치환 로직에
  배포 호스트명이 하드코딩되어 있어, 배포 주소 변경 시 함께 수정 필요
- **시크릿 관리** — MySQL/MinIO/JWT 시크릿이 저장소에 평문으로 포함되어 있어,
  외부 공개 또는 운영 배포 전 반드시 교체 필요
- **모델 서버 타임아웃 없음** — 배치 모델 런 HTTP 호출은 타임아웃이 제거되어 있어,
  모델 서버가 응답하지 않으면 런이 장시간 대기할 수 있음
- **nginx의 `/tool/image`, `/tool/text` 라우트** — 해당 프론트엔드가 제거되어 동작하지
  않는 경로 (접속 시 404)

---

## 12. 인용

본 소프트웨어를 연구에 활용한 경우 아래와 같이 인용

```bibtex
@software{keti_annotation_tool,
  title  = {annotation-tool: Annotation platform for reviewing auto-labeled LiDAR driving data},
  author = {{Korea Electronics Technology Institute}},
  year   = {2026},
  url    = {https://github.com/Canlab-KADIF/annotation-tool},
  note   = {Developed under IITP grant RS-2023-00232046}
}
```

---

## 13. 라이선스

[Apache License 2.0](LICENSE) — 제3자 고지는 [NOTICE](NOTICE) 참고
본 소프트웨어는 [Xtreme1](https://github.com/xtreme1-io/xtreme1) (Apache License 2.0) 기반 파생 저작물임

---

## 14. 사사

본 연구는 과학기술정보통신부 및 정보통신기획평가원의 자율주행기술개발혁신사업의 지원을 받아
수행된 연구임 (RS-2023-00232046, 비정상 주행 데이터 전송을 통한 클라우드 기반 원인 분석 기술 개발)

This work was partly supported by Institute of Information & communications Technology
Planning & Evaluation (IITP) grant funded by the Korea government(MSIT)
(No.2023-00232046, Development of cloud-based cause analysis technology by transmission
of abnormal driving data)

# NetPicker — Windows 앱별 분할 라우팅 및 네트워크 차단기 (WFP)

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | **한국어**

**WFP(Windows Filtering Platform) 커널 드라이버**를 기반으로 하는 Windows 앱별 분할 라우팅 및 인터넷 차단 도구입니다. 서로 다른 애플리케이션을 특정 아웃바운드 NIC에 바인딩하며, 규칙은 커널에서 시행됩니다. 대상 NIC를 사용할 수 없으면 앱은 **fail-closed**(차단) 상태가 되며 절대 기본 경로로 폴백하지 않습니다. GUI는 PySide6 + Qt Quick(`FluentWinUI3` 다크 테마)으로 구축되었습니다. 오픈 소스 ForceBindIP 대안입니다.

> 이 빌드는 **테스트 서명 빌드**입니다. 드라이버는 Microsoft의 공식 서명/WHQL 인증을 받지 않았으며 개인 또는 내부 테스트 머신에서만 사용하도록 의도되었습니다. 설치 전에 Secure Boot를 반드시 비활성화하고 Windows 테스트 서명을 활성화해야 합니다. [보안 및 알려진 제한 사항](#보안-및-알려진-제한-사항)을 참조하세요.

## 목차

- [기능](#기능)
- [스크린샷](#스크린샷)
- [빠른 시작](#빠른-시작)
- [사용 가이드](#사용-가이드)
- [소스 환경 설정 및 실행](#소스-환경-설정-및-실행)
- [빌드 및 패키징](#빌드-및-패키징)
- [저장소 구조](#저장소-구조)
- [자주 묻는 질문 (FAQ)](#자주-묻는-질문-faq)
- [보안 및 알려진 제한 사항](#보안-및-알려진-제한-사항)
- [관련 문서](#관련-문서)
- [라이선스](#라이선스)

## 기능

- **커널 수준 앱별 분할 라우팅**: WFP `ALE_BIND_REDIRECT` + `ALE_CONNECT_REDIRECT` + `ALE_AUTH_CONNECT` 차단 + 아웃바운드 가드. 프록시, 루프백 릴레이 또는 상주 모니터가 필요하지 않습니다. UDP 바인드 재작성과 TCP 연결 재작성 모두 커널에서 수행됩니다. 경로 규칙은 실행 파일의 전체 정규 경로와 일치하므로 다른 폴더의 동일한 이름 exe는 영향을 받지 않습니다.
- **커널 수준 앱 차단**: 제로 타깃 엄격 규칙과 `FwpsFlowAbort0`의 조합으로 새 연결을 차단하고 기존 TCP/UDP 흐름을 즉시 해제합니다.
- **설계상 fail-closed**: 대상 NIC가 다운/비활성화되었거나, 주소 패밀리가 누락되었거나, 새 흐름의 로컬 주소가 대상과 일치하지 않으면 바인딩된 앱만 차단됩니다. 트래픽은 절대 기본 경로로 유출되지 않으며 바인딩되지 않은 앱은 영향을 받지 않습니다.
- **관련 프로세스 자동 번들링**: 기본 앱을 바인딩하거나 차단하면 제품 설치 루트 전체를 재귀적으로 검색하여 업데이터, 헬퍼, 서비스, 자식 프로세스를 관련 exe로 자동 추가합니다(8개 제한 없음, 남은 512개 규칙 예산으로만 제한, %SystemRoot%의 OS 소유 바이너리는 자동 추가 안 함). 실행 중 새로 나타나는 관련 프로세스도 자동으로 규칙을 채워 넣습니다. 행은 기본적으로 `N related` 배지로 접혀 있으며 확장할 수 있습니다. 모드 변경/재바인딩/제거는 전체 그룹에 적용되며, 개별 관련 행은 여전히 별도로 관리할 수 있습니다.
- **앱 선택기**: 왼쪽에는 설치된 앱(시작 메뉴/바탕 화면 바로 가기에서 확인)과 실행 중인 앱을 병합한 목록이 표시되며, 검색 및 All/Running/Installed 필터와 다중 선택 체크박스가 제공됩니다. 오른쪽에는 선택된 트레이가 표시됩니다. 모든 `.exe`/`.lnk`를 추가할 수 있는 기본 Windows 파일 대화 상자도 사용할 수 있습니다.
- **NIC별 분할 목록**: 분할 목록에는 현재 선택한 대상 NIC에 바인딩된 앱만 표시됩니다. 다른 NIC에 바인딩된 앱은 숨겨지고 숨겨진 개수가 눈에 띄게 표시됩니다. 대상 NIC를 전환해도 기존 앱이 다시 바인딩되지는 않습니다.
- **다국어 UI**: 설정 → 언어에서 중국어 간체 / 영어 / 일본어 / 독일어 / 프랑스어 / 스페인어 / 이탈리아어 / 한국어 사이를 즉시 전환할 수 있으며, 선택 사항은 `settings.json`에 저장되어 재시작 후에도 유지됩니다.
- **실시간 모니터링**: 앱별 업로드/다운로드 속도(관리자 권한에서 TCP ESTATS), NIC 실시간 속도 및 60초 차트, NIC별 누적 트래픽(재설정 가능, 재시작 후에도 유지), 활성 연결 목록.
- **트레이 및 자동 시작**: 단일 인스턴스, 시작 시 영구 규칙 자동 로드; 종료 시 드라이버 규칙은 해제되지만 저장된 구성은 유지됩니다. 선택적으로 트레이로 최소화 및 권한 상승 로그온 자동 시작 작업을 지원합니다.
- **규칙 예산**: 분할과 차단은 최대 512개의 커널 규칙을 공유합니다(관련 헬퍼도 규칙 슬롯을 소비).

## 스크린샷

![분할 라우팅](docs/images/en/screenshot-split.png)

*분할 라우팅: 선택한 대상 NIC의 앱만 나열됩니다. "Add app" 버튼은 목록 카드 헤더에 있으며 관련 헬퍼는 "N related"로 접혀 있습니다.*

![앱 선택기](docs/images/en/screenshot-picker.png)

*앱 선택기: 왼쪽에서 로컬 앱을 검색/필터링/다중 선택하고, 오른쪽에서 선택한 앱을 검토하거나 기본 파일 선택기를 열 수 있습니다.*

![앱 차단](docs/images/en/screenshot-block.png)

*앱 차단: 실행 중인 앱을 오른쪽으로 끌어다 놓거나 "Select app" / "Manual select"를 사용하여 프로그램을 추가하세요.*

## 빠른 시작

### 시스템 요구 사항

- Windows 10 22H2 / Windows 11(64비트, Windows 10 22H2 VM 및 Windows 11 호스트에서 검증됨)
- 관리자 계정
- **Secure Boot 비활성화**(테스트 서명 드라이버에 필요)
- **Windows 테스트 서명 활성화**(설치 프로그램에서 처리하며 재부팅 필요)
- BitLocker/장치 암호화가 활성화된 경우 복구 키를 백업하거나 먼저 보호를 일시 중지하세요
- 최종 사용자에게는 패키지의 `NetPicker.exe`만 있으면 되며 Python이나 런타임 설치는 필요하지 않습니다

### 테스트 빌드 설치

1. 테스트 패키지(예: `NetPicker-friend-test.zip`)를 받아 **전체 폴더를 압축 해제**하여 고정된 위치(예: `D:\NetPicker`)에 두세요. `NetPicker.exe`만 복사하지 마세요. 패키지에는 `NetPicker.exe`, `tools\rulectl\wfp_setup.exe`, `build\poc0\NetPickerWfp.sys`, `NetPickerWfp.inf`, 테스트 인증서 및 설치/제거 스크립트가 포함되어 있습니다.
2. `1-*.cmd`(테스트 빌드 설치 스크립트)를 더블 클릭하고 UAC 프롬프트를 수락합니다. 스크립트는 다음을 수행합니다.
   - Secure Boot가 비활성화되어 있는지 확인합니다(그렇지 않으면 BIOS/UEFI에서 비활성화하라고 안내합니다).
   - 테스트 인증서를 로컬 컴퓨터의 `Trusted Root Certification Authorities` 및 `Trusted Publishers`에 가져옵니다.
   - `bcdedit /set testsigning on`을 실행하고 지금 또는 나중에 재부팅할지 묻습니다.
   - 재부팅 후 `1-*.cmd`를 다시 실행하면 커널 드라이버 서비스 `NetPickerWfpPoc0`와 필터 서비스 `NetPickerWfpAgent`를 등록 및 시작한 다음 `NetPicker.exe`를 실행합니다.
3. 바탕 화면 오른쪽 아래의 "Test Mode" 워터마크는 정상입니다. 설치 후 Secure Boot를 다시 활성화하지 마세요. 그렇지 않으면 드라이버를 로드할 수 없습니다.
4. NetPicker는 자동으로 관리자 권한을 요청합니다. 한 번에 하나의 인스턴스만 실행할 수 있으며 다시 실행하면 기존 창이 활성화됩니다.

### 제거 / 복원

`2-*.cmd`(제거/복원 스크립트)를 더블 클릭하고 안내에 따라 NetPicker를 닫고, 드라이버/필터 서비스와 테스트 인증서를 제거한 뒤 테스트 서명을 끕니다(일반적으로 재부팅 필요). 원하면 이후 BIOS/UEFI에서 Secure Boot를 다시 활성화하세요.

### 드라이버/서비스 수동 확인 (선택 사항)

`NetPicker.exe`만 업그레이드하려면 기존 드라이버/서비스를 유지한 채 이전 GUI를 종료하고 exe를 교체한 후 다시 시작하세요. 관리자 권한으로 실행:

```powershell
sc.exe query NetPickerWfpPoc0
sc.exe query NetPickerWfpAgent
```

드라이버를 다시 로드하려면 먼저 `NetPickerWfpAgent`를 중지한 다음 `NetPickerWfpPoc0`를 중지하고(먼저 드라이버를 중지하면 `sc stop`이 오류 1051을 반환) 다시 시작하세요. 드라이버는 언로드 시 추적 중인 흐름 컨텍스트를 제거하고 callout 등록을 해제하므로, 다시 로드한 뒤 `rulectl.py status`는 `bfeReady: 1`을 보고해야 합니다. 드라이버/서비스가 아직 설치되지 않았다면 [테스트 빌드 설치](#테스트-빌드-설치)를 따르거나 [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md)를 참조하세요.

## 사용 가이드

### 분할 라우팅

1. **대상 NIC 선택**: 오른쪽 "Target NIC" 카드 상단의 드롭다운을 사용합니다(USB / Ethernet / Wi-Fi 등). 새로 고침 버튼은 어댑터를 다시 열거합니다. 그 아래에는 NIC 상태, 실시간 속도, 60초 차트 및 누적 업로드/다운로드 총량이 있습니다. "Reset"은 실시간 속도, 연결 또는 규칙에 영향을 주지 않고 모든 NIC의 누적 카운터를 지웁니다.
2. **앱 추가**:
   - "Bound apps" 목록 카드 헤더의 오른쪽(목록 바로 위)에 있는 **Add app**을 클릭합니다.
   - 또는 탐색기에서 `.exe` / `.lnk` 파일을 목록 영역으로 끌어다 놓습니다.
   - 선택기에서 왼쪽에는 로컬 앱 목록이 표시됩니다. 설치된 앱은 시작 메뉴/바탕 화면 바로 가기에서 확인하여 현재 실행 중인 앱과 병합합니다. 검색하고 All / Running / Installed로 필터링하며 행을 클릭하여 다중 선택합니다. 오른쪽 "Selected apps" 트레이에서 확인 전에 항목을 제거할 수 있습니다. 현재 대상 NIC가 상단에 표시됩니다.
   - 목록에 없는 앱은 "Browse file…"을 클릭하여 기본 Windows 파일 대화 상자를 엽니다. "Bind selected"를 클릭하면 현재 대상 NIC에 바인딩되고 분할 페이지로 돌아갑니다. `.lnk` 바로 가기는 실제 `.exe` 경로로 확인됩니다.
3. **대상 NIC별로 필터링된 목록**: 왼쪽 "Bound apps" 목록에는 선택한 대상 NIC에 바인딩된 앱만 표시됩니다. 다른 NIC에 바인딩된 앱은 숨겨지며, 숨겨진 개수는 카드 부제목, 하단 알림 또는 빈 상태에 표시됩니다. NIC를 전환하면 목록만 바뀌며 기존 앱을 다시 바인딩하지 않습니다.
4. **Strict / Compat 모드**: 각 행의 "Mode" 버튼이 규칙을 전환합니다(기본 앱에 적용하면 전체 관련 그룹이 업데이트됨):
   - **Strict(기본값)**: 와일드카드 및 명시적 유니캐스트 바인드를 모두 재작성합니다(로컬 NIC를 명시적으로 바인딩하는 TIM, QQ, 게임 및 기타 UDP 앱에 권장).
   - **Compat**: 와일드카드 바인드만 재작성합니다. 비대상 주소에 대한 명시적 바인드는 fail-closed에 의해 차단되며 절대 기본 NIC로 폴백하지 않습니다.
   - 두 모드 모두 실패 시 기본 NIC로 폴백하지 않습니다.
5. **관련 프로세스 자동 번들링**: 기본 앱을 바인딩하면 제품 설치 루트 전체를 재귀적으로 검색하여 업데이터, 헬퍼, 패키지 관리자 구성 요소 등을 동일한 NIC를 대상으로 하는 관련 규칙으로 추가합니다(8개 제한 없음, 남은 512개 규칙 예산으로만 제한, `%SystemRoot%`의 OS 소유 바이너리는 제외). 백그라운드 검사가 새로 시작된 헬퍼, 자식 프로세스, Windows 서비스를 계속 발견하여 누락된 규칙을 자동으로 채웁니다. 목록은 기본적으로 기본 행만 표시하며, 각 행의 `N related` 배지로 그룹을 확장/축소할 수 있습니다(자식 행에는 "Related" 배지가 있음). 재바인딩하거나 모드를 변경하면 전체 그룹이 업데이트됩니다. 기본 앱을 제거하면 그룹이 제거되고, 자식 하나를 제거하면 해당 자식만 제거됩니다. 별도로 차단된 헬퍼는 차단된 상태로 유지됩니다. 공간이 부족하면 기본 앱이 우선하고 알림이 표시됩니다.
6. **실시간 데이터 및 연결**: 각 규칙 행에는 대상 주소, 프로토콜, 상태 및 실시간 업로드/다운로드 속도가 표시됩니다. 아래의 "Live connections" 카드에는 바인딩된 앱의 활성 소켓과 규칙에 포함되지 않았지만 비루프백 트래픽이 있는 프로세스/서비스(역할: 앱/서비스/헬퍼/자식, 사유: 시스템 소유/규칙 예산 부족)가 표시됩니다. 바인딩된 앱 중 로컬 IP가 규칙 대상과 다른 소켓은 오래된 연결로 표시되며, "오래된 연결 끊기"로 종료하여 현재 규칙에 따라 다시 연결하게 할 수 있습니다. 앱별 속도는 관리자 권한의 TCP ESTATS(IPv4 TCP 연결)에 의존하며, UDP 전용, IPv6 전용 또는 유휴 연결은 `0 B/s`로 표시될 수 있습니다. NIC 수준 실시간 속도는 시스템 카운터에서 가져옵니다.
7. **규칙 적용 시점**: 새로 추가된 분할 규칙은 기본적으로 Strict이며 즉시 적용됩니다. 실행 시 앱은 `rules.json`을 로드하고 규칙을 다시 푸시합니다. 규칙을 추가/재바인딩/전환한 후에는 "Live connections" 카드의 "오래된 연결 끊기"(드라이버 `FwpsFlowAbort0` + IPv4 TCP `SetTcpEntry` 폴백)로 기존 연결/이전 소켓을 종료하거나 앱을 완전히 종료했다가 다시 시작하여 새 규칙에 따라 다시 연결되도록 해야 합니다. 그때까지 기존 연결은 절대 기본 경로로 유출되지 않습니다(Strict 모드에서 커널 가드가 이전 소스 주소를 차단).

### 앱 차단

- 왼쪽 "Local apps" 목록에는 실행 중인 데스크톱 앱이 표시됩니다(검색 가능). 앱을 오른쪽 "Blocked apps" 카드로 끌어다 놓으면 해당 앱의 모든 네트워크가 즉시 차단됩니다. 상단 표시줄의 **Select app** 또는 왼쪽의 **Manual select**를 클릭하여 기본 Windows 파일 대화 상자에서 `.exe`/`.lnk`를 추가하거나, 외부 파일을 오른쪽 카드에 놓을 수도 있습니다.
- 커널은 제로 타깃 엄격 규칙 + `FwpsFlowAbort0`을 사용합니다. 기존 TCP/UDP 연결은 중단되고 새 연결은 `ALE_AUTH_CONNECT`에서 차단됩니다.
- 차단 시에도 제품 설치 루트 전체를 재귀적으로 검색합니다(8개 제한 없음, 남은 512개 규칙 예산으로만 제한, `%SystemRoot%`의 OS 소유 바이너리는 제외). 관련 행은 기본적으로 `N related` 배지로 접혀 있습니다. 기본 앱을 다시 끌어다 놓거나 "Restore"를 클릭하면 전체 그룹이 복원되고, 자식 하나를 복원하면 해당 자식만 복원됩니다. "Restore all"은 차단 목록을 지웁니다.
- 차단 목록은 `C:\ProgramData\NetPicker\blocked_apps.json`에 저장되고 드라이버로 푸시하기 전에 분할 규칙과 병합됩니다(차단된 앱당 하나의 제로 타깃 엄격 규칙; 분할과 공유하여 최대 512개 규칙; 공간이 부족하면 기본 앱을 유지하고 생략된 헬퍼를 알림).
- **차단이 분할보다 우선**: 앱이 분할 및 차단 규칙 모두와 일치하면 차단 규칙이 적용됩니다. 차단을 해제하면 분할 규칙이 남아 있는 경우 자동으로 다시 활성화됩니다.
- **참고**: 번들된 헬퍼에는 다른 소프트웨어와 공유되는 구성 요소(예: `WindowsPackageManagerServer.exe`, `winget.exe`)가 포함될 수 있습니다. 이를 차단하면 동일한 실행 파일의 다른 로컬 호출자에게 영향을 줍니다. 필요하지 않으면 기본 행의 `N related` 배지를 확장하여 해당 자식을 개별적으로 복원하세요.

### 설정 및 트레이

- **Windows 시작 시 실행**: 권한 상승 로그온 예약 작업 `NetPickerAutostart`를 생성하며, 트레이로 최소화된 상태로 시작합니다(`--minimized`). 선택을 해제하면 작업이 제거됩니다.
- **닫을 때 트레이로 최소화**: 선택하면 창을 닫아도 트레이로 숨겨지기만 하며 규칙은 계속 활성 상태입니다. 트레이 아이콘을 왼쪽 클릭/더블 클릭하면 기본 창이 표시되고, 오른쪽 클릭하면 "Show main window" 또는 "Exit and release rules"를 제공합니다.
- 선택을 해제하면 닫을 때 확인을 요청하고 종료합니다. 종료 시(또는 트레이의 "Exit and release rules") 드라이버 규칙과 영구 저장된 규칙 blob을 지우지만 `rules.json` / `blocked_apps.json`은 유지되며 다음 실행 시 자동으로 다시 로드됩니다.
- **언어**: 설정 페이지의 "Language" 드롭다운에서 중국어 간체 / 영어 / 일본어 / 독일어 / 프랑스어 / 스페인어 / 이탈리아어 / 한국어를 선택합니다. UI가 즉시 업데이트되며 선택 사항은 향후 실행을 위해 자동으로 저장됩니다.
- 설정 페이지에는 커널 엔진 상태, 드라이버 버전, 규칙 수, 재작성/차단 카운터, 자동 시작 및 트레이 상태가 표시됩니다.

### 데이터 및 상태 파일

| 경로 | 용도 |
| --- | --- |
| `C:\ProgramData\NetPicker\rules.json` | 분할 규칙(대상 NIC 주소, 모드, 관련 그룹 정보) |
| `C:\ProgramData\NetPicker\blocked_apps.json` | 차단된 앱 목록(관련 그룹 포함) |
| `C:\ProgramData\NetPicker\settings.json` | 자동 시작, 트레이로 최소화, UI 언어 등의 환경 설정 |
| `C:\ProgramData\NetPicker\traffic_stats.json` | NIC별 누적 업로드/다운로드 바이트(재시작 후에도 유지, UI에서 재설정 가능) |
| `C:\ProgramData\NetPicker\icons\` | 캐시된 앱 아이콘 |
| `HKLM\SOFTWARE\NetPicker\RuleSetV1` | 재부팅/BFE 재시작 후 `NetPickerWfpAgent`가 재생하는 영구 저장 규칙 blob |

백업하거나 마이그레이션하려면 처음 네 개의 JSON 파일을 복사하세요. 총 규칙은 최대 512개로 제한됩니다(분할과 차단이 공유).

## 소스 환경 설정 및 실행

### 개발 요구 사항

| 구성 요소 | 버전 / 참고 |
| --- | --- |
| OS | Windows 10/11 x64(관리자 권한) |
| Python | 3.12 x64(3.12.3에서 검증됨) |
| GUI 런타임 | PySide6 6.12.1(Qt Quick / FluentWinUI3), shiboken6 6.12.1 |
| 시스템 / COM | psutil(7.2.2 검증됨, >=5.9), pywin32(312 검증됨, >=306) |
| 패키징(선택 사항) | PyInstaller(6.22.3 검증됨) |
| 드라이버 빌드(선택 사항) | Visual Studio 2019/2022 Build Tools + Windows 10 SDK/WDK, 테스트 서명 도구 |

GUI는 자체 포함된 PySide6 앱입니다. 최종 사용자에게는 패키지의 `NetPicker.exe`만 필요하며 Python을 설치할 필요가 없습니다.

### 복제 및 종속성 설치

```powershell
git clone https://github.com/1378059546/NetPicker-Windows-Per-App-Router.git
cd NetPicker-Windows-Per-App-Router
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

선택적 빌드 종속성:

```powershell
pip install pyinstaller
```

> 프록시를 통해 GitHub/PyPI에 액세스하는 경우 먼저 `HTTP_PROXY` / `HTTPS_PROXY` 또는 pip 미러를 구성하세요.

### 소스에서 GUI 실행

드라이버와 필터 서비스가 설치되어 실행 중인지 확인한 후(참조: [빠른 시작](#빠른-시작) 및 [WFP 빌드 참고](docs/wfp-poc0-build.md)) 저장소 루트에서 실행하세요:

```powershell
python netpicker_main.py
```

- 권한 상향 없이 실행하면 관리자 권한을 요청하고 다시 실행됩니다(UAC). 단일 인스턴스 뮤텍스 `Global\NetPickerGuiSingleton_v1`은 중복 실행 시 기존 창을 활성화합니다.
- 시작 시 `C:\ProgramData\NetPicker`에서 규칙을 로드하여 드라이버로 푸시합니다. 트레이에 숨겨진 상태로 시작하려면 `--minimized`를 사용하세요.
- **데모 모드**는 실제 규칙을 읽거나 쓰지 않고 WFP 드라이버를 건드리지 않으므로 UI 디버깅 및 스크린샷에 편리합니다:

```powershell
python netpicker_main.py --demo
python netpicker_main.py --demo --page 0 --screenshot build\split.png
```

`--page 0|1|2`은 Split / Block / Settings를 선택합니다.

### 드라이버 및 규칙 상태 확인

```powershell
python .\tools\rulectl\rulectl.py status
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py list-rules
```

`status`는 `driverVersion: 2`, `bfeReady: 1`, `rulesLoaded: 1`(규칙이 로드된 경우)을 보고해야 하며, `packetsRewritten` / `packetsBlocked`는 트래픽에 따라 증가합니다.

### 드라이버 빌드, 설치 및 필터 서비스 (고급)

- `scripts\build-poc0.ps1`은 `driver\driver.c` 및 `driver\callout.c`를 MSVC `cl.exe` / `link.exe`로 컴파일하여 테스트 서명된 `build\poc0\NetPickerWfp.sys`를 생성하고 `NetPickerWfp.inf`를 복사합니다. 스크립트에는 VS2019 Build Tools(MSVC 14.29) 및 Windows Kits 10.0.19041.0 경로가 하드코딩되어 있으므로, 설치 환경에 맞게 조정하거나 Visual Studio + WDK로 `driver\NetPickerWfp.vcxproj`를 여세요.
- 전체 단계와 주의 사항은 [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md)를 참조하세요. 일반적인 관리자 권한 명령:

```powershell
# Enable test signing (Secure Boot must be off; takes effect after reboot)
bcdedit /set testsigning on

# Register and start the kernel driver service
sc.exe create NetPickerWfpPoc0 type= kernel start= auto binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc.exe start NetPickerWfpPoc0

# Install and start the user-mode filter service (NetPickerWfpAgent, replays rules)
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service
```

- `callout.c`에서 WFP 레이어/콜백을 변경한 후에는 `tools\rulectl\wfp_setup.c` → `wfp_setup.exe`도 다시 빌드하세요(`docs/wfp-poc0-build.md`에 컴파일 명령어 있음).

## 빌드 및 패키징

`packaging/NetPicker.spec`은 QML UI, 아이콘 및 PySide6 QML 런타임을 단일 `NetPicker.exe`로 번들합니다. 저장소 루트에서:

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath build\gui-dist --workpath build\gui-work packaging\NetPicker.spec
```

출력은 `build\gui-dist\NetPicker.exe`입니다. 배포 패키지에는 드라이버/서비스 파일도 포함해야 합니다([테스트 빌드 설치](#테스트-빌드-설치) 참조). exe만 복사하면 커널 드라이버를 설치할 수 없습니다.

## 저장소 구조

```text
NetPicker/
├─ netpicker_main.py         # Qt GUI entry, single instance, elevation, --demo/--screenshot
├─ netpicker_qt.py           # Qt Quick backend (properties/slots, sampling, tray, rule push)
├─ netpicker_core.py         # Rule/block persistence, merging, related scan, watchdog
├─ adapters.py / launcher.py # NIC enumeration and .lnk shortcut resolution
├─ qml/                      # Main.qml, pages/, components/ (AppPicker, NpCard, ...)
├─ driver/                   # WFP callout driver (driver.c/callout.c/.inf/.vcxproj)
├─ tools/rulectl/            # rulectl.py and wfp_setup.c/exe
├─ monitor/                  # TCP ESTATS statistics module
├─ scripts/                  # Driver build/install/uninstall scripts
├─ packaging/NetPicker.spec  # PyInstaller spec
├─ requirements.txt          # Python runtime dependencies
├─ docs/                     # WFP design docs, compatibility matrix, build notes
└─ assets/                   # App icon
```

## 자주 묻는 질문 (FAQ)

**Q: Secure Boot를 비활성화하고 테스트 서명을 활성화해야 하는 이유는 무엇인가요?**

A: 드라이버는 Microsoft의 공식/WHQL 서명이 아닌 로컬 테스트 인증서로 서명됩니다. Secure Boot가 켜져 있으면 테스트 서명 드라이버를 로드할 수 없습니다. 바탕 화면의 "Test Mode" 워터마크는 정상입니다. 공개 배포에는 EV 코드 서명 인증서와 Microsoft 증명/WHQL이 필요합니다.

**Q: 실행 후 창이 없거나 다시 실행해도 아무 일도 일어나지 않나요?**

A: 인스턴스가 이미 실행 중인지 확인하고(단일 인스턴스는 기존 창을 활성화) 관리자 권한으로 실행 중인지 확인하세요. 첫 실행 시 드라이버와 규칙을 로드하는 데 몇 초가 걸립니다. 로그는 `%TEMP%\netpicker-qml.log` 및 `%TEMP%\netpicker-crash.log`에 있습니다.

**Q: 방금 추가한 앱이 분할 목록에 표시되지 않는 이유는 무엇인가요?**

A: 목록에는 현재 선택한 대상 NIC에 바인딩된 앱만 표시됩니다. 해당 NIC로 전환하거나 카드 부제목/하단 알림에 "N apps on other NICs hidden"이라고 표시되어 있는지 확인하세요.

**Q: 앱이 온라인인데도 실시간 앱 속도가 0 B/s로 표시되는 이유는 무엇인가요?**

A: 앱별 속도는 관리자 권한의 Windows TCP ESTATS에 의존하며 IPv4 TCP 연결의 바이트 델타만 계산합니다. UDP 전용, IPv6 전용, TCP 연결이 없는 앱 또는 유휴 앱은 `0 B/s`로 표시됩니다. NIC 수준 속도와 누적 총량은 시스템 카운터에서 가져오며 전체 트래픽을 반영합니다. 여러 규칙을 추가한 후에도 앱이 계속 0으로 표시되면 최신 버전으로 업데이트하세요(샘플링 잘림 버그가 수정되었습니다).

**Q: 한 앱을 차단했는데 다른 소프트웨어도 차단된 이유는 무엇인가요?**

A: 공유 구성 요소(예: `WindowsPackageManagerServer.exe`, `winget.exe`, 일반 업데이터)가 자동으로 번들링되었을 수 있습니다. 차단 목록에서 기본 행의 `N related` 배지를 확장하고 해당 자식을 개별적으로 복원하세요.

**Q: NIC가 연결 해제되거나 IP가 변경되면 바인딩된 앱이 기본 NIC로 폴백되나요?**

A: 아니요. 규칙은 fail-closed입니다. 대상 NIC를 사용할 수 없거나, 주소 패밀리 대상이 누락되었거나, 새 흐름의 로컬 주소가 일치하지 않으면 해당 앱만 차단되며 절대 기본 경로로 폴백하지 않고 바인딩되지 않은 앱은 영향을 받지 않습니다. NIC가 복구되거나 IP가 변경되면 워치독(~0.18초)이 새 기본 IP를 따라가 다시 동작합니다. 기존 연결은 "오래된 연결 끊기"로 종료하거나 앱을 재시작할 수 있습니다.

**Q: 규칙, 모드 또는 NIC를 변경한 후에도 앱이 여전히 이전 경로를 사용하는 이유는 무엇인가요?**

A: Windows는 연결이 설정될 때 송신 인터페이스를 선택하며 기존 소켓은 자동으로 다시 바인딩되지 않습니다. "Live connections" 카드에서 "오래된 연결 끊기"를 클릭하여 바인딩된 앱의 이전 연결을 종료하거나(드라이버 추적 흐름 + IPv4 TCP 폴백), 앱을 완전히 종료한 후 다시 시작하세요. 그때까지 커널 가드가 이전 소스 주소를 차단하여 절대 기본 NIC로 폴백하지 않습니다.

**Q: UWP 앱이나 모든 게임이 지원되나요?**

A: UWP / AppContainer 패키지 제품군 매칭은 구현되지 않았으며 해당 앱은 자동으로 나열되지 않습니다. 끌어다 놓거나 찾아보기로 추가해 볼 수 있지만 네트워크가 가로채지지 않을 수 있습니다. 일부 안티치트/보호된 프로세스는 테스트 서명 드라이버와 함께 차단하거나 실행을 거부할 수 있습니다.

## 보안 및 알려진 제한 사항

- 테스트 서명 드라이버와 설치 프로그램은 신뢰할 수 있는 개인/내부 테스트 머신에서만 사용하도록 의도되었습니다. 민감한 데이터가 있거나, 기업 보안 정책으로 관리되거나, 재부팅이 불편한 BitLocker를 사용하는 머신에는 설치하지 마세요. 공유/다중 사용자 머신에는 설치하지 마세요(PoC IOCTL 보안 설명자가 허용적임).
- UWP / AppContainer 패키지 제품군 매칭은 구현되지 않았습니다. 설치 디렉터리 밖의 시스템 서비스나 COM 브로커는 실행 시 실행 파일/서비스/프로세스 트리로 발견·보고되지만, `%SystemRoot%`의 OS 소유 바이너리는 자동 추가되지 않으며 비루프백 트래픽이 있을 때만 미커버 항목으로 표시됩니다.
- 제품 트리에서 자동 번들링된 관련 프로세스에는 다른 소프트웨어와 공유되는 일반 구성 요소가 포함될 수 있으므로 필요하면 개별적으로 제거하거나 복원하세요. `%SystemRoot%`의 OS 소유 바이너리는 자동 추가되지 않습니다.
- 새 규칙이 적용되기 전에 생성된 명시적으로 바인딩된 UDP 흐름(일부 게임/IM 앱)은 드라이버 추적 흐름 테이블에 없을 수 있습니다. "오래된 연결 끊기"(추적 흐름은 드라이버가 종료, IPv4 TCP는 `SetTcpEntry` 폴백) 또는 앱 재시작으로 새 규칙에 따라 다시 연결하게 하세요. 그때까지 fail-closed 가드가 기본 NIC로의 폴백을 방지합니다.
- 앱별 실시간 속도는 IPv4 TCP ESTATS만 지원하므로 UDP 전용 또는 IPv6 전용 연결은 트래픽이 분할되더라도 `0 B/s`로 표시될 수 있습니다.
- 총 규칙 제한은 512개입니다(분할 + 차단 공유, 관련 헬퍼가 슬롯 소비).
- 현재 Windows 10 22H2 VM(드라이버 중지/재로드 포함)과 Windows 11 호스트에서만 검증되었으며 다른 Windows 버전 및 ARM64는 검증되지 않았습니다. 공개 배포를 위해서는 드라이버 정식 서명, IOCTL ACL 강화, 설치 프로그램 패키징이 필요합니다.

## 관련 문서

- [docs/wfp-plan.md](docs/wfp-plan.md) — WFP 계획 및 전체 설계
- [docs/wfp-compat-matrix.md](docs/wfp-compat-matrix.md) — 호환성 매트릭스, 구현 참고 사항 및 검증 기록
- [docs/wfp-poc0-build.md](docs/wfp-poc0-build.md) — 드라이버 빌드, 설치 및 디버깅

## 라이선스

프로젝트 코드는 MIT 라이선스에 따라 배포됩니다. [`LICENSE`](LICENSE)를 참조하세요. 타사 구성 요소(PySide6, psutil, pywin32 등)는 자체 라이선스를 따릅니다.

---

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | **한국어** · [맨 위로](#netpicker)

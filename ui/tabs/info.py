from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

version = "v0.4.1"
update = """
__v0.4.1__
변경
    * 일부 표지 인식 문제 해결
    * 일부 여백 인식 문제 해결
    * 폴더 열기 스레드 종료 문제 해결
    * 다운로더가 시간을 지키지 않는 문제 해결

__v0.4.0__
변경
    * 인식 최적화
    * 삽화 최적화
    * 다운로더 최적화
    * 제미나이 목록에서 쓸데없는 모델 제거
    * 캐싱 방식 변경
    * 다운로더 해상도 옵션 제거

추가
    * 루비 태그 인식 설정 추가 (기본값 on)
        * 이미지 to EPUB 설정 > 분할/이미지 > OCR 옵션 > 루비 적용
    * 전송 화질(제미나이에게 보내는 화질) 옵션 추가
        * 이미지 to EPUB 설정 > 분할/이미지 > OCR 옵션 > 전송 화질
    * 제미나이 추론 설정 옵션 추가
        * 이미지 to EPUB 설정 > Gemini > 설정 > 추론 능력

__v0.3.3__
변경
    * 문단 병합 로직 관련 문제 해결
        * 일부 문장이 잘리는 문제 해결
        * 문장이 무분별하게 병합되는 문제 해결
        * 일부 <strong> 태그가 <h1>이 되는 문제 해결
        
__v0.3.2__
변경
    * 삽화 인식 강화
    * 폴더 선택 스크롤 자연스럽게 변경
    
추가
    * EPUB 생성 시 삽화 페이지 나누기 옵션 추가
        * 이미지 to EPUB 설정 > EPUB 디자인 > 삽화를 별도 페이지로 분리
    * 시리즈 기능 도입
        * 다운로드한 작품을 시리즈로 묶음
    * EPUB / PDF / ZIP 파일 생성 여부 표시
    
__v0.3.1__
변경
    * 재시도가 제대로 작동하지 않는 문제 해결
    * 목차의 파란 텍스트가 삽화로 인식 되는 문제 해결
    * 만화의 여백이 생기는 문제 해결
    * 긴 삽화 자르기 옵션이 만화 모드에서 안 보이게 변경
    
추가
    * 만화 표지 자르기 박스 추가
    * out 폴더 열기 버튼 추가

__v0.3.0__
변경
    * 검수 과정에서 잘못된 위치에 목차를 삽입하는 문제 수정
    * 검수 과정에서 잘못된 삭제를 하는 문제 수정
    * 검수 과정에서 대화 기호 추가 메소드 삭제
    * 목차 중복 삭제 강화
    * 삽화 인식 누락 문제 일부 해결
    * 더 이상 이미지 숫자가 아닌 페이지 수로 나타나도록 변경
    * 문장 합체 로직 개선
    * 태그 인식이 안되는 문제 개선
    
추가
    * 다운로더에서 폴더 열기 버튼 추가
    * 다운로더에서 스크롤이 존재하는 긴 삽화 스캔 가능
    * 다운로더에서 프로그래스바 추가
    * 다운로더에서 시작 시 설정창 숨김
    * 삽화를 자를 시 자른 부분 수정 가능

__v0.2.1__
변경
    * 이미지 줄 메기기 기능이 제대로 작동 하지 않는 문제 해결
    * 사용자 요청 사항을 무시하는 문제 일부 해결
    * 재OCR 시 줄을 더 가까운 걸로 지정하게 변경
    * 사용자 요청 사항 지정 다양화

__v0.2.0__
변경
    * 기존 검수 시 완전히 다른 문장으로 고쳐버리는 문제 수정
    * 검수 프롬프트 강화
    * 비교 표시 오류 수정
    * OCR 검수창 확대 축소 추가
    * 제미나이 모델 확인 후 선택
    * 폴더를 열 때 스레드 오류로 꺼지던 문제 해결
    * 미리보기 목차와 실제 목차가 다른 문제 해결
추가
    * 이미지 위에 줄 넘버 표시
    * 검수 시 줄 수가 맞지 않으면 재OCR 옵션 추가
        * 이미지 to EPUB 설정 > 최종 검수 > 줄 수 불일치 재OCR
        * 묶음량 선택 가능
    * 시스템 설정 추가
        * 이미지 to EPUB 설정 > 시스템
        * 미리보기 계산 스레드 수 선택 가능
    * 표지 미리보기 기능 추가
        * 이제 폴더 선택 시 파일창이 아니라 표지 창이 나옴
    
__v0.1.1__
변경
    * 검수 표시 기능 변경
    * 문장 추가 시 한번 더 체크

__v0.1.0__
검수 강화
    * 기존 검수에서 전체 쓰기 권한으로 인한 환각이 강해 이를 수정
    * 검수 과정 중 잘못된 위치에 목차를 삽입하는 문제 수정
    * 검수를 한번 더 검수하여 환각 감소
    * 검수 캐쉬를 하여 토큰 절약
    * 목차 검수를 먼저하여 목차 검수 결과로 검수
로그 뷰어 변경
    * 로그를 창으로 바꾸어 디자인
    * 탭으로 나눔
    * 비교 기능 추가

__v0.0.3__
인식 결과 오탐색으로 글자가 가운데 정렬 되는 문제 해결
인식 결과 오탐색으로 문맥이 이어지지 않는 문제 해결

동일 옵션으로 적용 안됨 문제 해결

프로그램 컬러 디자인 변경
프리뷰 버튼 및 상태창 디자인 변경

이미지 인식 최적화
비동기 이미지 인식

삽화 한번에 보기 버튼 추가
삽화 합치기 버튼 추가
추가 자르기 버튼 추가

EPUB 재생성 버튼 추가
백업 안내 라벨 추가

정보탭 추가

스플레시 추가
"""

github_url = "https://github.com/Minekmj/Mine-BookWalker-Downloader"
releases_url = "https://github.com/Minekmj/Mine-BookWalker-Downloader/releases"

class InfoTab(QWidget):
    settingsChanged = Signal()

    def __init__(self, initial_settings=None, parent=None):
        super().__init__(parent)
        initial_settings = initial_settings or {}
        root = QVBoxLayout(self)
        root.setSpacing(16)

        info_group = QGroupBox("프로그램 정보 및 업데이트")
        info_layout = QVBoxLayout(info_group)

        info_layout.addWidget(QLabel(f"현재 버전: {version}"))
        
        links_layout = QHBoxLayout()
        github_button = QPushButton("GitHub 페이지 바로가기")
        github_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(github_url)))
        releases_button = QPushButton("릴리스 바로가기")
        releases_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(releases_url)))
        links_layout.addWidget(github_button)
        links_layout.addWidget(releases_button)
        info_layout.addLayout(links_layout)

        info_layout.addWidget(QLabel("업데이트 내역"))
        self.update_notes = QPlainTextEdit()
        self.update_notes.setReadOnly(True)
        self.update_notes.setPlainText(
            '\n'.join(update.splitlines()[1:])
        )
        info_layout.addWidget(self.update_notes)
        root.addWidget(info_group)
        
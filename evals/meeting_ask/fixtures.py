"""Synthetic MeetingPeek events and hand-labeled meeting Q&A cases."""

from datetime import datetime, timedelta, timezone


MEMBERS = {1: "김하린", 2: "이도윤", 3: "박서아", 4: "최민재"}


def make_meeting(meeting_id, title):
    return {
        "meetingId": meeting_id,
        "meetingTitle": title,
        "members": MEMBERS,
        "events": [],
        "canvasSnapshot": [],
    }


def append(meeting, kind, actor, payload, element=None):
    seq = len(meeting["events"]) + 1
    start = datetime(2026, 12, 18, 1, tzinfo=timezone.utc)
    meeting["events"].append({
        "seq": seq, "type": kind, "who": actor, "el": element,
        "payload": payload, "at": (start + timedelta(seconds=seq * 12)).isoformat(),
    })
    return seq


def chat(meeting, actor, content):
    message_id = meeting["meetingId"] * 1000 + len(meeting["events"]) + 1
    return append(meeting, "CHAT", actor, {"messageId": message_id, "content": content})


def create(meeting, actor, element, kind, data, restored_from=None):
    payload = {"type": kind, "version": 0, "data": data}
    if restored_from:
        payload["restoredFrom"] = restored_from
    meeting["canvasSnapshot"].append({"elementId": element, "type": kind, "data": data})
    return append(meeting, "ELEMENT_CREATE", actor, payload, element)


def move(meeting, actor, element, x):
    item = next(item for item in meeting["canvasSnapshot"] if item["elementId"] == element)
    before = {"type": item["type"], "version": 0, "data": item["data"]}
    item["data"] = {**item["data"], "x": x}
    return append(meeting, "ELEMENT_UPDATE", actor, {
        "version": 1, "before": before, "data": item["data"],
    }, element)


def delete(meeting, actor, element):
    item = next(item for item in meeting["canvasSnapshot"] if item["elementId"] == element)
    meeting["canvasSnapshot"].remove(item)
    return append(meeting, "ELEMENT_DELETE", actor, {
        "before": {"type": item["type"], "version": 0, "data": item["data"]},
    }, element)


def short_meeting():
    m = make_meeting(901, "지도 앱 발표 범위와 데모")
    chat(m, 1, "외부 심사가 8분이라 발표는 검색과 즐겨찾기에 집중하기로 확정해요.")
    create(m, 2, 11, "MEMO", {"x": 20, "y": 10, "text": "카카오 로그인"})
    chat(m, 3, "카카오 로그인은 심사용 앱 등록 승인이 데모 전에 안 나와요. 이번 발표에서 빼요.")
    delete(m, 2, 11)
    chat(m, 4, "검색 데모는 제가 맡고 수요일 오후 3시까지 준비할게요.")
    chat(m, 1, "iOS TestFlight는 제안만 나온 상태예요. 기기 확보 뒤에 정해요.")
    create(m, 2, 12, "MEMO", {"x": 50, "y": 10, "text": "즐겨찾기 데모"})
    chat(m, 2, "검색 흐름이 위에 있어야 발표 순서를 읽기 쉬워요. 즐겨찾기 메모를 오른쪽으로 옮길게요.")
    move(m, 2, 12, 320)
    create(m, 4, 13, "MEMO", {"x": 80, "y": 80, "text": "리허설 메모"})
    move(m, 4, 13, 370)
    create(m, 3, 14, "TABLE", {"x": 20, "y": 250, "cells": [
        ["구간", "시간"], ["검색", "3분"], ["즐겨찾기", "2분"],
    ]})
    chat(m, 1, "검색 데모 담당은 바꾸기로 했어요. 민재님은 리허설만 하고 검색 데모는 서아님이 맡아요. 기한은 그대로예요.")
    chat(m, 3, "네, 제가 검색 데모 수요일 오후 3시까지 준비할게요.")
    return m


TOPICS = [
    ("검색 결과", "검색어 하나를 입력하고 목록의 첫 카드가 화면에 표시되는지 확인했어요."),
    ("지도 핀", "확대와 축소를 번갈아 실행해 핀과 지명 표시가 겹치는 구간을 기록했어요."),
    ("스크린샷", "발표 슬라이드용 캡처의 브라우저 크기와 확대 배율을 실제 발표 장비와 비교했어요."),
    ("시연 멘트", "설명을 읽다가 손이 멈추는 부분에 표시를 남겨 다음 리허설 때 볼 수 있게 했어요."),
    ("네트워크", "연결이 느린 상태에서 목록과 빈 화면 문구에 어떤 차이가 보이는지 캡처했어요."),
    ("글자 크기", "모바일 폭에서 안내 문구의 두 번째 줄이 버튼을 가리지 않는지 확인했어요."),
    ("스크롤", "카드가 여러 장일 때 위아래로 이동하며 제목과 본문이 자연스럽게 이어지는지 봤어요."),
    ("공용 장비", "해상도와 브라우저 전체 화면 설정을 비교하고 발표 파일을 열어 봤어요."),
    ("키보드", "탭 키로 첫 버튼부터 목록까지 이동하고 현재 포커스 위치를 기록했어요."),
    ("시각 효과", "화면 전환 효과를 캡처하면서 설명 타이밍과 겹치는 구간을 따로 표시했어요."),
    ("배경 색상", "밝은 화면과 어두운 화면에서 글자와 구분선이 어떻게 보이는지 비교했어요."),
    ("오디오", "발표 장비의 출력 상태를 확인하고 공유 창으로 넘어가는 동작을 연습했어요."),
]


def rehearsal(m, stop_at, phase):
    while len(m["events"]) < stop_at:
        seq = len(m["events"]) + 1
        topic, action = TOPICS[(seq - 1) % len(TOPICS)]
        prefix = f"{phase} 리허설 {seq}번째 기록이에요. {topic}을 살폈어요. {action}"
        # Repeated topic word intentionally pressures lexical retrieval on one case.
        detail = (
            " 이 단계에서는 초대 링크를 열기만 했고 정책이나 유효기간은 논의하지 않았어요."
            if seq % 3 == 0 else
            " 같은 화면을 발표자와 관찰자 위치에서 한 번씩 보고 눈에 띄는 차이만 묶어 두었어요."
        )
        chat(m, (seq - 1) % len(MEMBERS) + 1, prefix + detail)


def long_meeting():
    m = make_meeting(902, "팀 지도 앱 통합 리허설")
    chat(m, 1, "첫 접속 때 화면 전환을 줄여야 해요. 게스트 모드는 계정 없이 지도부터 보게 하려고 넣었어요.")
    chat(m, 2, "비상시 읽는 안내문은 종이 한 장으로 충분해요. QR을 찍는 곳에 비치할게요.")
    chat(m, 3, "초대 링크의 유효기간은 24시간이에요. 밤에 보낸 초대도 다음 날 출근해서 받을 수 있게 했어요.")
    chat(m, 4, "서버 점검에 쓸 이름은 오리온이에요. 다른 환경과 구분하려는 임시 표시예요.")
    create(m, 1, 21, "MEMO", {"x": 10, "y": 10, "text": "오리온"})
    chat(m, 1, "철도역 출구는 글자로도 이어 읽혀야 해요. 색만으로 갈아타는 길을 구분하기 어려워요.")
    create(m, 4, 22, "MEMO", {"x": 80, "y": 50, "text": "실시간 인원 그래프"})
    chat(m, 3, "실시간 인원 그래프는 집계 API 응답이 5초씩 밀려요. 발표에서 제외하고 메모를 지워요.")
    delete(m, 4, 22)
    chat(m, 2, "오프라인 지도는 이번 데모에 넣기로 했어요. 행사장 인터넷이 불안정할 수 있어요.")
    rehearsal(m, 139, "오전")
    chat(m, 1, "오프라인 지도 결정을 바꿔요. 지도 캐시 용량이 400MB라 이번 데모에서는 제외해요.")
    chat(m, 2, "운영팀 인수인계 문서 초안은 제가 맡을게요. 목요일까지예요.")
    rehearsal(m, 269, "오후")
    chat(m, 3, "운영팀 인수인계 문서 초안 담당은 민재님으로 변경해요. 마감도 금요일 오후 2시로 바꿔요.")
    chat(m, 4, "네, 인수인계 문서 초안을 금요일 오후 2시까지 제가 전달할게요.")
    chat(m, 3, "발표 범위에는 넣지 않고 논의만 다시 보려고 실시간 인원 그래프 메모를 복원해요.")
    create(m, 3, 23, "MEMO", {"x": 190, "y": 70, "text": "실시간 인원 그래프"},
           {"elementId": 22, "seq": 9})
    rehearsal(m, 312, "종료 전")
    chat(m, 4, "운영팀 최종 승인자는 아직 정해지지 않았어요. 인수인계 문서 작성자와는 별도로 정할게요.")
    return m


def case(number, meeting, category, question, answer, evidence_groups=(), *,
         status="ANSWERED", element=None, deleted=()):
    return {
        "id": f"Q{number:02}", "meetingId": meeting, "category": category,
        "question": question, "elementId": element, "expectedStatus": status,
        "expectedAnswer": answer, "evidenceGroups": evidence_groups,
        "expectedDeletedItems": deleted,
    }


def fixtures():
    short = short_meeting()
    long = long_meeting()
    empty = make_meeting(903, "아직 시작하지 않은 회의")
    board_only = make_meeting(904, "발언 없이 편집한 보드")
    create(board_only, 1, 31, "MEMO", {"x": 40, "y": 10, "text": "주차"})
    move(board_only, 1, 31, 210)

    cases = [
        case(1, 901, "확정", "이번 발표에서 어디에 집중하기로 했어?",
             "발표 시간이 8분이라 검색과 즐겨찾기에 집중하기로 했어요.", [[1]]),
        case(2, 901, "삭제 이유", "카카오 로그인은 왜 발표에서 빠졌어?",
             "심사용 앱 등록 승인이 데모 전에 나오지 않아서 제외했어요.", [[3]]),
        case(3, 901, "담당 변경", "검색 데모 최종 담당자랑 마감이 뭐야?",
             "박서아님이 수요일 오후 3시까지 준비해요.", [[14]]),
        case(4, 901, "미정", "iOS TestFlight 배포 확정했어?",
             "제안만 나왔고 기기 확보 뒤에 정하기로 했어요.", [[6]]),
        case(5, 901, "캔버스 표", "보드의 발표 시간표에서 즐겨찾기는 몇 분이야?",
             "즐겨찾기는 2분이에요.", [[12]]),
        case(6, 901, "요소 변경 이유", "즐겨찾기 메모를 왜 오른쪽으로 옮겼어?",
             "검색 흐름을 위에 둬 발표 순서를 읽기 쉽게 하려고 옮겼어요.", [[8], [9]],
             element=12),
        case(7, 901, "요소 이유 없음", "리허설 메모를 옮긴 이유가 뭐야?",
             "이유를 말한 대화는 없고 이동 이력이 있어요.", [[11]],
             status="HISTORY_ONLY", element=13),
        case(8, 901, "범위 밖", "지도 API 월간 계약 금액은 얼마야?",
             "회의 기록에서 계약 금액을 찾을 수 없어요.", status="NOT_FOUND"),
        case(9, 901, "삭제 항목", "발표에서 지운 로그인 아이디어를 찾아줘.",
             "삭제된 카카오 로그인 메모예요. 심사용 앱 등록 승인이 데모 전에 나오지 않아 제외했어요.",
             [[3]], deleted=[{"seq": 4, "elementId": 11}]),
        case(10, 902, "초반 키워드 일치", "게스트 모드를 왜 넣었어?",
             "계정 없이 지도부터 보게 해서 첫 접속 때 화면 전환을 줄이려고 넣었어요.", [[1]]),
        case(11, 902, "초반 바꿔 말한 질문", "종이로 뽑아 둔 긴급 설명서는 어디서 받아?",
             "QR을 찍는 곳에 비치해요.", [[2]]),
        case(12, 902, "초반 반복 키워드", "초대 링크 유효기간은 얼마고 왜 그렇게 잡았어?",
             "24시간이에요. 밤에 보낸 초대도 다음 날 출근해서 받을 수 있게 정했어요.", [[3]]),
        case(13, 902, "초반 바꿔 말한 질문", "점검용 환경을 뭐라고 부르지?",
             "서버 점검 대상 환경을 오리온이라고 불러요.", [[4]]),
        case(14, 902, "초반 바꿔 말한 질문", "환승 경로에 왜 텍스트 표시가 필요해?",
             "색만으로 갈아타는 길을 구분하기 어렵기 때문이에요.", [[6]]),
        case(15, 902, "번복", "오프라인 지도는 처음에 왜 넣기로 했고 최종적으로 왜 빠졌어?",
             "처음엔 행사장 인터넷이 불안정할 수 있어 넣기로 했지만, 캐시가 400MB라 최종 제외했어요.",
             [[10], [140]]),
        case(16, 902, "담당 변경", "인수인계 문서 초안 최종 담당자와 마감은?",
             "최민재님이 금요일 오후 2시까지 전달해요.", [[270, 271]]),
        case(17, 902, "미정과 담당 구분", "운영팀 최종 승인자는 민재님이야?",
             "최종 승인자는 미정이에요. 민재님은 문서 초안 담당자예요.", [[313], [270, 271]]),
        case(18, 902, "복원된 요소의 원본 이력", "이 복원된 그래프가 원래 발표에서 빠졌던 이유는?",
             "집계 API 응답이 5초씩 밀려서 원래 발표에서 제외했어요.", [[8], [9]],
             element=23),
        case(19, 903, "빈 회의", "오늘 정한 일정이 있어?",
             "아직 기록된 대화나 보드 변경이 없어요.", status="EMPTY"),
        case(20, 904, "채팅 없는 요소", "주차 메모는 왜 옮겼어?",
             "이유를 말한 대화는 없고 이동 이력이 있어요.", [[2]],
             status="HISTORY_ONLY", element=31),
    ]
    return {m["meetingId"]: m for m in (short, long, empty, board_only)}, cases

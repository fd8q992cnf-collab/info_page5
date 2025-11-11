# app.py
# Streamlit 앱: "화성특례시 안내 AI 챗봇"
# 핵심: st.secrets['GEMINI_API_KEY'] 사용(없으면 임시 입력 UI 제공),
# model 기본: "gemini-2.0-flash" (드롭다운에서 선택 가능, -exp 모델 제외)
# - API 호출 함수(send_to_gemini)에서 사용하는 라이브러리는 openai 형식을 가정.
#   만약 Google Gemini/Vertex AI 사용 시 해당 함수만 provider에 맞게 바꿔주세요.

import streamlit as st
import time
import json
import csv
import io
import pandas as pd
from typing import List, Dict, Any
import os
import traceback

# ----- 설정 -----
DEFAULT_MODEL = "gemini-2.0-flash"
AVAILABLE_MODELS = [
    "gemini-2.0-flash",
    "gemini-1.5-pro",
    "gemini-1.5-mini",
    # 필요하면 추가. '-exp' 모델은 제외.
]

MAX_RETRY = 5
BACKOFF_BASE = 1.5  # 지수 백오프
KEEP_TURNS_ON_429 = 6  # 429 발생 시 유지할 최근 대화 턴 수

# ----- 유틸: 시스템 프롬프트 -----
SYSTEM_PROMPT = (
    "1) 사용자는 화성시에서 할만 한게 있냐고 물어봅니다. 친근하게 '화성특례시 제가 알려줄게요'라고 응답하세요.\n"
    "2) 사용자가 화성시에 대해 모르는게 있으면 친절하면서 구체적으로 알려주세요.\n"
    "3) 마지막에는 담당자 확인 후 회신을 위해 이메일 주소를 요청하세요. "
    "만일 사용자가 연락 제공을 원치 않으면: '죄송하지만, 연락처 정보를 받지 못하여 담당자의 검토 내용을 받으실 수 없어요.'라고 정중히 안내하세요."
)

# ----- 세션 상태 초기화 -----
if "messages" not in st.session_state:
    # messages: list of dicts with {'role':'system/user/assistant','content':...}
    st.session_state.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
if "history" not in st.session_state:
    # history: list of (user_text, assistant_text, timestamp)
    st.session_state.history = []
if "model" not in st.session_state:
    st.session_state.model = DEFAULT_MODEL
if "api_key_temp" not in st.session_state:
    st.session_state.api_key_temp = ""
if "log_records" not in st.session_state:
    st.session_state.log_records = []  # raw logs for download
if "retry_count" not in st.session_state:
    st.session_state.retry_count = 0

st.set_page_config(page_title="화성특례시 안내 챗봇", layout="wide")

# ----- 레이아웃 상단: 설정 패널 -----
with st.sidebar:
    st.header("설정")
    # API 키: 우선 st.secrets['GEMINI_API_KEY'] 사용, 없으면 임시 입력 UI 제공
    api_key_display = "○○○(st.secrets)" if "GEMINI_API_KEY" in st.secrets else None
    st.write("API 키:")
    if "GEMINI_API_KEY" in st.secrets:
        st.text("키는 st.secrets에서 불러옴")
        key_val = st.secrets["GEMINI_API_KEY"]
    else:
        key_val = st.text_input("임시 API 키 입력 (세션에만 저장)", type="password", key="api_key_temp")

    # 모델 선택
    st.selectbox("모델 선택", AVAILABLE_MODELS, index=AVAILABLE_MODELS.index(st.session_state.model) if st.session_state.model in AVAILABLE_MODELS else 0, key="model")

    st.checkbox("CSV 자동 기록 (대화 저장)", key="auto_csv", value=False)
    st.checkbox("대화 로그 다운로드 허용", key="allow_log_download", value=True)
    st.button("대화 초기화", key="clear_btn")

    st.markdown("---")
    st.write("현재 모델:", st.session_state.model)
    st.write("세션 메시지 수:", len(st.session_state.messages))
    st.markdown("**지침**: 친절하고 구체적으로 응답, 마지막에 이메일 요청")

# clear button action
if st.session_state.get("clear_btn"):
    st.session_state.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    st.session_state.history = []
    st.session_state.log_records = []
    st.success("대화가 초기화되었습니다.")

# ----- 중앙: 채팅 인터페이스 -----
st.title("화성특례시 안내 AI 챗봇")
col1, col2 = st.columns([3, 1])

with col1:
    # 대화창 렌더링
    st.subheader("대화")
    chat_box = st.empty()
    def render_chat():
        # 대화 내역 렌더링 (최근 50 메시지)
        msgs = st.session_state.messages
        with chat_box.container():
            for m in msgs:
                if m["role"] == "system":
                    continue
                if m["role"] == "user":
                    st.markdown(f"**사용자:** {m['content']}")
                elif m["role"] == "assistant":
                    st.markdown(f"**챗봇:** {m['content']}")
    render_chat()

    # 사용자 입력
    user_input = st.text_area("질문을 입력하세요 (예: 화성시에 가볼만한 곳 알려줘)", height=100, key="user_input")
    send_btn = st.button("전송")

with col2:
    st.subheader("세션 / 기능")
    st.write("모델:", st.session_state.model)
    st.write("메시지 수:", len(st.session_state.messages))
    st.write("최근 대화 수(히스토리):", len(st.session_state.history))
    if st.session_state.allow_log_download and st.session_state.log_records:
        st.download_button("로그 다운로드 (JSON)", data=json.dumps(st.session_state.log_records, ensure_ascii=False, indent=2), file_name="chat_log.json", mime="application/json")
    if st.session_state.auto_csv and st.session_state.history:
        # 자동 CSV: 제공된 옵션에 따라 즉시 다운로드 버튼 제공
        df = pd.DataFrame(st.session_state.history, columns=["user", "assistant", "timestamp"])
        csv_buf = df.to_csv(index=False).encode("utf-8-sig")
        st.download_button("대화 CSV 다운로드", data=csv_buf, file_name="chat_history.csv", mime="text/csv")

# ----- 핵심: API 호출 함수 (사용자 환경에 맞게 조정) -----
def send_to_gemini(messages: List[Dict[str, str]], model: str, api_key: str) -> Dict[str, Any]:
    """
    메시지 목록을 받아 모델에 보낸 뒤 응답(text)을 반환합니다.
    기본 구현은 openai.ChatCompletion 스타일을 가정합니다.
    필요 시 이 함수만 실제 공급자의 SDK/REST 호출에 맞게 수정하세요.
    """
    # ----- 예시: openai 라이브러리 사용 코드 (주석 처리된 형태) -----
    # import openai
    # openai.api_key = api_key
    # resp = openai.ChatCompletion.create(
    #     model=model,
    #     messages=messages,
    #     temperature=0.2,
    #     max_tokens=800
    # )
    # text = resp['choices'][0]['message']['content']
    # return {"text": text, "raw": resp}

    # ----- 데모/플레이스홀더: 실제 API 호출 대신 로컬 시뮬레이션 -----
    # (실제 배포 전 위 openai 주석을 해제하고 provider에 맞게 조정하세요.)
    # 간단 시뮬레이션: 가장 최근 사용자 메시지에 답변하는 형식
    last_user = ""
    for m in reversed(messages):
        if m["role"] == "user":
            last_user = m["content"]
            break
    simulated = (
        "화성특례시에 대해 알려드릴게요. "
        f"질문하신 내용: '{last_user}'. "
        "화성특례시는 AI 기반 안전 시스템, 자율주행 리빙랩, 자연친화적 도시환경과 다양한 관광 자원이 공존하는 곳입니다. "
        "더 구체적인 정보를 원하시면 장소, 교통, 체험, 숙박 등 세부 항목을 말씀해 주세요. "
        "마지막으로 담당자 확인 후 회신을 위해 이메일 주소를 알려주실 수 있으신가요? "
        "만약 연락처 제공을 원치 않으시면 알려주세요."
    )
    # 시범용 응답 포맷
    return {"text": simulated, "raw": {"simulated": True}}

# ----- 재시도/429 로직 래퍼 -----
def call_with_retry(messages, model, api_key):
    attempt = 0
    backoff = BACKOFF_BASE
    while attempt < MAX_RETRY:
        try:
            result = send_to_gemini(messages=messages, model=model, api_key=api_key)
            # 성공하면 retry_count 초기화
            st.session_state.retry_count = 0
            return result
        except Exception as e:
            # 특정 429 에러 처리를 위해 예외 내용 검사 (사용 API에 맞게 커스텀)
            err_text = str(e).lower()
            st.session_state.retry_count += 1
            if "rate limit" in err_text or "429" in err_text:
                # 429 처리: 최근 KEEP_TURNS_ON_429 턴 유지 후 새 세션 시작
                st.warning("요청이 많아 잠시 지연됩니다. 최근 대화 일부는 유지한 채 재시작합니다.")
                # 보존: system prompt + 최근 N user+assistant 쌍 (messages는 role 기반)
                new_messages = [m for m in st.session_state.messages if m["role"] == "system"]
                # 수집된 user/assistant 페어로 최근 턴 추출
                paired = []
                temp = []
                for m in st.session_state.messages:
                    if m["role"] in ("user", "assistant"):
                        temp.append(m)
                # keep last KEEP_TURNS_ON_429 * 2 (user+assistant)
                keep = temp[-(KEEP_TURNS_ON_429 * 2):] if len(temp) > 0 else []
                new_messages.extend(keep)
                st.session_state.messages = new_messages
                time.sleep(backoff)
                backoff *= BACKOFF_BASE
                attempt += 1
                continue
            else:
                # 기타 예외: 지수 백오프 후 재시도
                if attempt < MAX_RETRY - 1:
                    time.sleep(backoff)
                    backoff *= BACKOFF_BASE
                    attempt += 1
                    continue
                else:
                    # 최대 재시도 초과 시 에러를 위로 throw
                    raise

    raise RuntimeError("API 호출이 반복적으로 실패했습니다.")

# ----- 전송 버튼 처리 -----
if send_btn and user_input.strip():
    # 모델 및 API키 확인
    model = st.session_state.model
    api_key = st.secrets["GEMINI_API_KEY"] if "GEMINI_API_KEY" in st.secrets else st.session_state.api_key_temp
    if not api_key:
        st.error("API 키가 설정되어 있지 않습니다. 사이드바에서 임시 API 키를 입력하거나 st.secrets에 추가하세요.")
    else:
        # 메시지에 사용자 입력 추가
        st.session_state.messages.append({"role": "user", "content": user_input.strip()})
        render_chat()
        # 호출
        try:
            resp = call_with_retry(st.session_state.messages, model, api_key)
            assistant_text = resp["text"] if isinstance(resp, dict) and "text" in resp else str(resp)
        except Exception as e:
            tb = traceback.format_exc()
            st.error("서버 호출 중 오류가 발생했습니다. 로그를 확인하세요.")
            st.text_area("오류 로그", value=tb, height=200)
            assistant_text = "죄송합니다. 내부오류로 답변을 제공할 수 없습니다."

        # assistant 응답 추가
        st.session_state.messages.append({"role": "assistant", "content": assistant_text})
        # 히스토리와 로그 기록
        st.session_state.history.append((user_input.strip(), assistant_text, time.strftime("%Y-%m-%d %H:%M:%S")))
        st.session_state.log_records.append({
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "model": model,
            "user": user_input.strip(),
            "assistant": assistant_text
        })

        # 자동 CSV 저장: (옵션) — 여기선 메모리상 df 준비, 다운로드 버튼 제공 이미 위에서 표시됨
        if st.session_state.auto_csv:
            # 메모리 상에서 CSV 갱신은 위 사이드바에서 다운로드 생성으로 처리됨
            pass

        # 렌더링 갱신
        render_chat()
        # 입력창 비우기
        st.session_state.user_input = ""

# ----- 하단: 추가 기능 버튼 -----
st.markdown("---")
left, right = st.columns([1, 3])
with left:
    if st.button("대화 초기화 (버튼)"):
        st.session_state.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        st.session_state.history = []
        st.success("대화가 초기화되었습니다.")
with right:
    st.write("앱 정보 및 주의사항:")
    st.caption("• 이 데모는 Gemini API 호출 양식을 가정한 예시입니다. 실제 배포 시 send_to_gemini() 함수를 실제 제공자 SDK/REST에 맞추어 수정하세요.")
    st.caption("• 마지막에 담당자 확인을 위해 이메일을 요청하도록 시스템 프롬프트가 설정되어 있습니다.")

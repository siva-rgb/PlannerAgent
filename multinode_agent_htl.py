# from typing import Annotated, List, Optional, TypedDict
# from langgraph.graph import StateGraph, END
# from langchain_core.messages import BaseMessage, HumanMessage
# from langchain_openai import ChatOpenAI
# from langchain_core.tools import tool
# from langgraph.prebuilt import ToolNode
# from langchain_core.prompts import ChatPromptTemplate
# from langgraph.graph.message import add_messages
# import uuid
# from pydantic import BaseModel, Field
# import os
# from datetime import datetime
# from dotenv import load_dotenv
# import re
# import wikipedia
# load_dotenv()

# # secrets & artifacts to make the connection with 
# token      = os.getenv("MODEL_API_KEY")
# endpoint   = "https://models.github.ai/inference"
# model_name = "openai/gpt-4o"
# tavliy_key= os.getenv("TAVILY_KEY")

# # state
# class AgentState(TypedDict):
#     # messages to track the user messages
#     messages: Annotated[List[BaseMessage],add_messages] = Field(default_factory=List)
#     # list of plan created by 
#     plan: List[str]
#     # execution of current task
#     current_task:int
#     # message from currently executed task
#     task_message: List[str]
#     #final answert
#     final_answer: str
#     need_clarification: bool
#     clarification_question: Optional[str]
#     approval: bool

# # ─────────────────────────────────────────────────────────────────────────────
# # Tools
# # ─────────────────────────────────────────────────────────────────────────────
# @tool
# def wikipedia_tool(query: str) -> str:
#     """Search Wikipedia and return a summary."""
#     try:
#         return wikipedia.summary(query, sentences=5)
#     except Exception as e:
#         return f"Error: {str(e)}"
# # @tool
# # def websearch_tool(qery: str)-> str:
# #     """Tavily Search tool for doing open websearch"""

# #     tivily_client= TavilyClient()

# @tool
# def calculator_tool(expression: str) -> str:
#     """Evaluate a mathematical expression and return the result."""
#     try:
#         return str(eval(expression, {"__builtins__": {}}))
#     except Exception as e:
#         return f"Error: {str(e)}"


# @tool
# def current_year_tool(_: str = "") -> str:
#     """Returns the current year."""
#     # FIX: was datetime.datetime.now() but datetime is already imported directly
#     return str(datetime.now().year)


# @tool
# def extract_year_tool(text: str) -> str:
#     """Extract a 4-digit year from text."""
#     match = re.search(r"\b(19|20)\d{2}\b", text)
#     return match.group(0) if match else "Year not found"


# tool_list = [wikipedia_tool, calculator_tool, current_year_tool, extract_year_tool]


# # ─────────────────────────────────────────────────────────────────────────────
# # LLM factory
# # ─────────────────────────────────────────────────────────────────────────────
# def build_llm(tools=None):
#     llm = ChatOpenAI(api_key=token, base_url=endpoint, model=model_name)
#     if tools:
#         llm = llm.bind_tools(tools)
#     return llm


# planner_llm  = build_llm()
# task_llm     = build_llm(tool_list)
# finalize_llm = build_llm()

# system_prompt = """You are a planning agent.
# Your task is to understand the user query and break it into a minimal list of clear, atomic steps.
# Return ONLY a valid Python list of strings. Do NOT explain anything.
# Example: ["Step 1", "Step 2", "Step 3"]"""

# planner_prompt = ChatPromptTemplate.from_messages([
#     ("system", system_prompt),
#     ("human", "{input}"),
# ])



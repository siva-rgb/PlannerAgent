from typing import List, Annotated, TypedDict
import os
import uuid
import re
from datetime import datetime
import asyncio

from langgraph.graph import StateGraph, END
from langchain_core.messages import HumanMessage, BaseMessage
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import ToolNode
from langgraph.graph.message import add_messages
from langgraph.checkpoint.memory import MemorySaver
from langchain_core.tools import tool
from langchain_core.prompts import ChatPromptTemplate
from dotenv import load_dotenv
from tavily import TavilyClient
import wikipedia

load_dotenv()

# token= os.getenv("OPEN_ROUTER_KEY")

token= os.getenv("MODEL_API_KEY")
# endpoint   = "https://models.github.ai/inference"
# endpoint= "https://openrouter.ai/api/v1"
# model_name = "stepfun/step-3.5-flash:free"
endpoint = "https://models.github.ai/inference"
model_name = "openai/gpt-4o"
tavliy_key= os.getenv("TAVILY_KEY")

# ─────────────────────────────────────────────────────────────────────────────
# State
# ─────────────────────────────────────────────────────────────────────────────
class AgentState(TypedDict):
    messages: Annotated[List[BaseMessage], add_messages]
    # structured plan for the task
    plan:             List[str]
    current_task_no:  int
    # result of every executed task
    result:           List[str]
    final_answer:     str


# ─────────────────────────────────────────────────────────────────────────────
# Tools
# ─────────────────────────────────────────────────────────────────────────────
@tool
def wikipedia_tool(query: str) -> str:
    """Search Wikipedia and return a summary."""
    try:
        return wikipedia.summary(query, sentences=5)
    except Exception as e:
        return f"Error: {str(e)}"
# @tool
# def websearch_tool(qery: str)-> str:
#     """Tavily Search tool for doing open websearch"""

#     tivily_client= TavilyClient()

@tool
def calculator_tool(expression: str) -> str:
    """Evaluate a mathematical expression and return the result."""
    try:
        return str(eval(expression, {"__builtins__": {}}))
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def current_year_tool(_: str = "") -> str:
    """Returns the current year."""
    # FIX: was datetime.datetime.now() but datetime is already imported directly
    return str(datetime.now().year)


@tool
def extract_year_tool(text: str) -> str:
    """Extract a 4-digit year from text."""
    match = re.search(r"\b(19|20)\d{2}\b", text)
    return match.group(0) if match else "Year not found"


tool_list = [wikipedia_tool, calculator_tool, current_year_tool, extract_year_tool]


# ─────────────────────────────────────────────────────────────────────────────
# LLM factory
# ─────────────────────────────────────────────────────────────────────────────
def build_llm(tools=None):
    llm = ChatOpenAI(api_key=token, base_url=endpoint, model=model_name)
    if tools:
        llm = llm.bind_tools(tools)
    return llm


planner_llm  = build_llm()
task_llm     = build_llm(tool_list)
finalize_llm = build_llm()

system_prompt = """You are a planning agent.
Your task is to understand the user query and break it into a minimal list of clear, atomic steps.
Return ONLY a valid Python list of strings. Do NOT explain anything.
Example: ["Step 1", "Step 2", "Step 3"]"""

planner_prompt = ChatPromptTemplate.from_messages([
    ("system", system_prompt),
    ("human", "{input}"),
])


# ─────────────────────────────────────────────────────────────────────────────
# Nodes
# ─────────────────────────────────────────────────────────────────────────────
async def planner_node(state: AgentState):
    user_input    = state["messages"][-1].content
    plan_response = await planner_llm.ainvoke(
        planner_prompt.format_messages(input=user_input)
    )
    # Safely parse the list; fall back to a single-item list on failure
    try:
        plans = eval(plan_response.content)
        if not isinstance(plans, list):
            raise ValueError("Not a list")
    except Exception:
        plans = [plan_response.content]

    print(f"\n📋 Plan ({len(plans)} steps):")
    for i, step in enumerate(plans, 1):
        print(f"  {i}. {step}")

    return {
        "plan":            plans,
        "current_task_no": 0,
        "result":          [],
        "final_answer":    "",
    }


tool_node = ToolNode(tool_list)


async def task_node(state: AgentState):
    if state["current_task_no"] >= len(state["plan"]):
        return {}

    step = state["plan"][state["current_task_no"]]
    print(f"\n⚙️  Executing step {state['current_task_no'] + 1}: {step}")

    #pass the privious task information to current task
    context_lines= [
        f"step {i+1} ({state['plan'][i]}):{r}" 
        for i, r in enumerate(state["result"])
    ]
    if context_lines:
        prompt= prompt = (
            "Previous steps and their results:\n"
            + "\n".join(context_lines)
            + f"\n\nNow execute this next step using the above context: {step}"
        )
    else:
        prompt= step
    
    task_response = await task_llm.ainvoke([HumanMessage(content=prompt)])
    print(f"   Result: {task_response.content[:120]}{'...' if len(task_response.content) > 120 else ''}")

    return {
        "messages":        [task_response],
        "current_task_no": state["current_task_no"] + 1,
        "result":          state["result"] + [task_response.content],
    }


async def finalizer_node(state: AgentState):
    steps_summary = "\n".join(
        f"Step {i+1} — {state['plan'][i]}:\n  Result: {r}"
        for i, r in enumerate(state["result"])
    )
    prompt = f"""You are a helpful assistant that synthesises step-by-step work into a clear final answer.

User request: {state["messages"][0].content}

The following steps were executed:
{steps_summary}

Using the step results above, provide a concise, accurate and well-formatted final answer
that directly addresses the user request. Do NOT invent information that was not produced
by the steps. If the request is a calculation, show the working and state the final number
clearly. If the request is a research question, summarise the findings. Match the response
format to the nature of the request.
"""
    response = await finalize_llm.ainvoke([HumanMessage(content=prompt)])
    return {"final_answer": response.content}


# ─────────────────────────────────────────────────────────────────────────────
# Routing gates
# ─────────────────────────────────────────────────────────────────────────────
def tool_gate(state: AgentState) -> str:
    """After task_node: go to tools if there's a tool call, else check if done."""
    last = state["messages"][-1]
    if getattr(last, "tool_calls", None):
        return "tools"
    # No tool call — check if all steps are done
    if state["current_task_no"] >= len(state["plan"]):
        return "finalizer"
    return "executor"


# ─────────────────────────────────────────────────────────────────────────────
# Graph
# ─────────────────────────────────────────────────────────────────────────────
def build_graph():
    wf = StateGraph(AgentState)

    wf.add_node("planner",   planner_node)
    wf.add_node("executor",  task_node)
    wf.add_node("tools",     tool_node)
    wf.add_node("finalizer", finalizer_node)

    wf.set_entry_point("planner")
    wf.add_edge("planner", "executor")

    # FIX: ONE conditional_edges call from executor (was two, causing the ASCII crash)
    # tool_gate now handles all three outcomes: tools / executor (loop) / finalizer
    wf.add_conditional_edges(
        "executor",
        tool_gate,
        {
            "tools":     "tools",
            "executor":  "executor",
            "finalizer": "finalizer",
        },
    )

    wf.add_edge("tools", "executor")   # after tool runs, go back to executor
    wf.add_edge("finalizer", END)

    graph = wf.compile(checkpointer=MemorySaver())
    return graph


# ─────────────────────────────────────────────────────────────────────────────
# CLI runner
# ─────────────────────────────────────────────────────────────────────────────
async def run_graph():
    graph     = build_graph()
    thread_id = str(uuid.uuid4())
    config    = {"configurable": {"thread_id": thread_id}}

    # FIX: draw_mermaid() is reliable; print_ascii() crashes on complex graphs
    print("Graph structure (Mermaid):")
    print(graph.get_graph().draw_mermaid())
    print("\nEnter 'exit' to stop.\n")

    while True:
        user_input = input("You: ").strip()
        if not user_input:
            continue
        if user_input.lower() == "exit":
            print("Goodbye!")
            break

        response = await graph.ainvoke(
            {"messages": [HumanMessage(content=user_input)]},
            config=config,
        )
        print(f"\n📊 Final Answer:\n{response['final_answer']}\n")


if __name__ == "__main__":
    asyncio.run(run_graph())
let currentThreadId = localStorage.getItem("travel_thread_id") || null;
let latestAnswerMarkdown = "";
let waitingForApproval = false;

const AGENT_LABELS = {
  flight_agent: "✈️ Flight Agent",
  hotel_agent: "🏨 Hotel Agent",
  weather_agent: "🌦️ Weather Agent",
  budget_agent: "💰 Budget Agent",
  itinerary_agent: "🗓️ Itinerary Agent"
};

function setPrompt(text) {
  document.getElementById("userInput").value = text;
}

function setLoading(isLoading, mode = "draft") {
  const sendBtn = document.getElementById("sendBtn");
  const btnText = document.getElementById("btnText");
  const btnLoader = document.getElementById("btnLoader");
  const approveBtn = document.getElementById("approveBtn");
  const reviseBtn = document.getElementById("reviseBtn");

  sendBtn.disabled = isLoading;
  approveBtn.disabled = isLoading;
  reviseBtn.disabled = isLoading;

  if (isLoading && mode === "draft") {
    btnText.classList.add("hidden");
    btnLoader.classList.remove("hidden");
  } else {
    btnText.classList.remove("hidden");
    btnLoader.classList.add("hidden");
  }
}

function showError(message) {
  const errorBox = document.getElementById("errorBox");
  errorBox.textContent = message;
  errorBox.classList.remove("hidden");
  errorBox.scrollIntoView({ behavior: "smooth", block: "center" });
}

function hideError() {
  const errorBox = document.getElementById("errorBox");
  errorBox.classList.add("hidden");
  errorBox.textContent = "";
}

function renderMarkdown(element, markdown) {
  // Results include text from web searches, so sanitize before inserting HTML.
  if (typeof marked !== "undefined" && typeof DOMPurify !== "undefined") {
    element.innerHTML = DOMPurify.sanitize(marked.parse(markdown || ""));
  } else {
    element.innerText = markdown || "";
  }
}

function showWorkflow(data) {
  const section = document.getElementById("workflowSection");
  const reasoning = document.getElementById("supervisorReasoning");
  const chips = document.getElementById("agentChips");
  const guardrailBadge = document.getElementById("guardrailBadge");

  reasoning.textContent = data.supervisor_reasoning || "Supervisor routing completed.";
  chips.innerHTML = "";

  (data.selected_agents || []).forEach((agent) => {
    const chip = document.createElement("span");
    chip.className = "agent-chip";
    chip.textContent = AGENT_LABELS[agent] || agent;
    chips.appendChild(chip);
  });

  if (data.guardrail_allowed === false) {
    guardrailBadge.textContent = "Guardrail blocked";
    guardrailBadge.classList.add("blocked");
  } else {
    guardrailBadge.textContent = "Guardrail passed";
    guardrailBadge.classList.remove("blocked");
  }

  section.classList.remove("hidden");
}

function resultHeading(data) {
  if (data.guardrail_allowed === false) {
    return "Request Not Accepted";
  }
  if (data.request_type === "question") {
    return "Your Travel Answer";
  }
  return data.requires_approval ? "Draft Travel Plan" : "Your Final AI Travel Plan";
}

function clearResults() {
  latestAnswerMarkdown = "";
  document.getElementById("workflowSection").classList.add("hidden");
  document.getElementById("resultSection").classList.add("hidden");
}

function showResult(answer, data) {
  latestAnswerMarkdown = answer || "";

  const resultSection = document.getElementById("resultSection");
  const resultBox = document.getElementById("resultBox");
  const threadInfo = document.getElementById("threadInfo");
  const resultTitle = document.getElementById("resultTitle");

  renderMarkdown(resultBox, latestAnswerMarkdown);
  threadInfo.textContent = `Thread ID: ${data.thread_id}`;
  resultTitle.textContent = resultHeading(data);
  // There is nothing to copy or download from a refusal
  document.querySelector(".result-actions").classList.toggle(
    "hidden",
    data.guardrail_allowed === false
  );
  resultSection.classList.remove("hidden");

  resultSection.scrollIntoView({
    behavior: "smooth",
    block: "start"
  });
}

function showApproval(data) {
  waitingForApproval = true;
  const section = document.getElementById("approvalSection");
  const approvalRequest = document.getElementById("approvalRequest");
  approvalRequest.textContent = data.approval_request ||
    "Approve the draft or provide feedback before the final plan is generated.";
  section.classList.remove("hidden");
}

function hideApproval() {
  waitingForApproval = false;
  document.getElementById("approvalSection").classList.add("hidden");
  document.getElementById("approvalFeedback").value = "";
}

async function sendMessage() {
  hideError();

  if (waitingForApproval) {
    showError("Please approve or revise the current draft before starting another plan.");
    return;
  }

  const input = document.getElementById("userInput");
  const message = input.value.trim();

  if (!message) {
    showError("Please enter your travel request first.");
    return;
  }

  clearResults();
  setLoading(true, "draft");

  try {
    const response = await fetch("/api/travel", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        message: message,
        thread_id: currentThreadId
      })
    });

    const data = await response.json();

    if (!response.ok || !data.success) {
      throw new Error(data.error || "Something went wrong.");
    }

    currentThreadId = data.thread_id;
    localStorage.setItem("travel_thread_id", currentThreadId);

    showWorkflow(data);

    if (data.requires_approval) {
      showResult(data.itinerary || data.answer, data);
      showApproval(data);
    } else {
      hideApproval();
      showResult(data.answer, data);
    }
  } catch (error) {
    showError(error.message);
  } finally {
    setLoading(false, "draft");
  }
}

async function submitApproval(approved) {
  hideError();

  if (!currentThreadId || !waitingForApproval) {
    showError("There is no draft waiting for approval.");
    return;
  }

  const feedbackInput = document.getElementById("approvalFeedback");
  const feedback = feedbackInput.value.trim();

  if (!approved && !feedback) {
    showError("Please enter revision feedback before requesting changes.");
    feedbackInput.focus();
    return;
  }

  setLoading(true, "approval");

  try {
    const response = await fetch("/api/travel/approve", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        thread_id: currentThreadId,
        approved: approved,
        feedback: feedback
      })
    });

    const data = await response.json();

    if (!response.ok || !data.success) {
      throw new Error(data.error || "Could not resume the travel workflow.");
    }

    showWorkflow(data);
    hideApproval();

    // A revision returns a new draft that needs its own review.
    if (data.requires_approval) {
      showResult(data.itinerary || data.answer, data);
      showApproval(data);
    } else {
      showResult(data.answer, data);
    }
  } catch (error) {
    showError(error.message);
  } finally {
    setLoading(false, "approval");
  }
}

function copyResult() {
  const resultBox = document.getElementById("resultBox");
  const text = resultBox.innerText;

  if (!text) {
    return;
  }

  navigator.clipboard.writeText(text)
    .then(() => {
      const copyBtn = document.querySelector(".copy-btn");
      const oldText = copyBtn.textContent;
      copyBtn.textContent = "Copied!";

      setTimeout(() => {
        copyBtn.textContent = oldText;
      }, 1400);
    })
    .catch(() => {
      showError("Could not copy result.");
    });
}

// Add space before anything that would be cut by a page edge. A heading moves
// together with what follows it, and a table header with its first row.
function addPageBreaks(container, pageHeight) {
  const blocks = [...container.querySelectorAll("h1, h2, h3, h4, p, li, tr, hr")]
    .filter((block) => block.offsetHeight > 0);
  const top = container.getBoundingClientRect().top;
  const keepWithNext = (block) => /^H[1-4]$/.test(block.tagName) ||
    (block.tagName === "TR" && block.querySelector("th"));

  for (let index = 0; index < blocks.length; index += 1) {
    const first = blocks[index];
    while (keepWithNext(blocks[index]) && index < blocks.length - 1) {
      index += 1;
    }

    const start = first.getBoundingClientRect().top - top;
    const end = blocks[index].getBoundingClientRect().bottom - top;
    const pageEnd = (Math.floor(start / pageHeight) + 1) * pageHeight;

    if (end <= pageEnd || end - start > pageHeight) {
      continue;
    }

    // Push the whole table when its header moves, otherwise only this row.
    const isRow = first.tagName === "TR";
    const target = isRow && first.querySelector("th") ? first.closest("table") : first;
    const spacer = document.createElement(target.tagName === "TR" ? "tr" : "div");
    spacer.style.height = `${pageEnd - start}px`;
    if (target.tagName === "TR") {
      spacer.innerHTML = '<td colspan="100" style="border:0;padding:0"></td>';
    }
    target.before(spacer);
  }
}

function downloadPDF() {
  const pdfContent = document.getElementById("pdfContent");

  if (!latestAnswerMarkdown || !pdfContent) {
    showError("No travel plan available to download.");
    return;
  }

  const downloadBtn = document.querySelector(".download-btn");
  const oldText = downloadBtn.textContent;
  downloadBtn.textContent = "Preparing PDF...";
  downloadBtn.disabled = true;

  const options = {
    margin: 0.5,
    filename: "ai-travel-plan.pdf",
    image: {
      type: "jpeg",
      quality: 0.98
    },
    html2canvas: {
      scale: 2,
      useCORS: true,
      backgroundColor: "#ffffff",
      // Without this, the page's scroll position shifts the plan down in the PDF
      scrollX: 0,
      scrollY: 0
    },
    jsPDF: {
      unit: "in",
      format: "a4",
      orientation: "portrait"
    },
    // addPageBreaks() handles page breaks
    pagebreak: { mode: [] }
  };

  html2pdf()
    .set(options)
    .from(pdfContent)
    .toContainer()
    .get("container")
    .then(function (container) {
      const content = container.querySelector(".pdf-content");
      // Bottom spacing alone could otherwise create an empty last page.
      content.style.paddingBottom = "0";
      const lastBlock = content.querySelector(".result-box").lastElementChild;
      if (lastBlock) {
        lastBlock.style.marginBottom = "0";
      }
      // Shrink wide tables, which would otherwise be cut off at the page edge.
      content.querySelectorAll("table").forEach((table) => {
        for (let size = 95; size >= 60 && table.offsetWidth > content.clientWidth - 56; size -= 5) {
          table.style.fontSize = `${size}%`;
        }
        if (table.offsetWidth > content.clientWidth - 56) {
          table.style.overflowWrap = "anywhere";
        }
      });
      addPageBreaks(container, this.prop.pageSize.inner.px.height);
    })
    .save()
    .then(() => {
      downloadBtn.textContent = oldText;
      downloadBtn.disabled = false;
    })
    .catch(() => {
      downloadBtn.textContent = oldText;
      downloadBtn.disabled = false;
      showError("Could not download PDF.");
    });
}

document.addEventListener("keydown", function(event) {
  if (event.ctrlKey && event.key === "Enter") {
    sendMessage();
  }
});

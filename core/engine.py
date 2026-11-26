from core.schemas import TaskInput, TaskOutput


def run_pipeline(task: TaskInput) -> TaskOutput:
    """Replace the echo with the hackathon's inference pipeline."""
    return TaskOutput(result=task.text)

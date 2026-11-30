from typing import Literal

from pydantic import BaseModel, Field


class Scene(BaseModel):
    title: str = Field(description="Short title of this scene")
    narration: str = Field(description="Exactly what the narrator says during this scene")
    visual_plan: str = Field(
        description="Concrete description of what appears on screen and how it animates, in order"
    )


class Storyboard(BaseModel):
    topic: str
    scenes: list[Scene]


class SceneCode(BaseModel):
    code: str = Field(description="Complete Python source for the Manim scene file")


class VisualIssue(BaseModel):
    severity: Literal["blocker", "major", "minor"] = Field(
        description="blocker: wrong math or a misleading diagram; major: hard to read "
                    "(overlapping or cut-off text) or a key element of the plan missing; "
                    "minor: cosmetic")
    category: Literal["math", "geometry", "overlap", "offscreen", "legibility",
                      "plan_mismatch", "other"]
    frame: int = Field(description="Number of the frame (as labeled on the sheet) where it is visible")
    description: str = Field(description="What is wrong, concretely")
    fix: str = Field(description="How to change the scene to fix it")


class Critique(BaseModel):
    issues: list[VisualIssue]
    verdict: Literal["pass", "revise"] = Field(
        description="revise if and only if there is at least one blocker or major issue")

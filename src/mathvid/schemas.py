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

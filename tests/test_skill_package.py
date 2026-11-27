from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = {
    "vasp-sumo-plots": {"SKILL.md", "agents/openai.yaml"},
    "vasp-origin-tutorial-plots": {
        "SKILL.md",
        "agents/openai.yaml",
        "references/overline-workaround.md",
        "references/plot-plan.md",
        "scripts/clean_origin_overlines.py",
        "scripts/render_origin.mjs",
    },
}


def test_retained_skill_resource_inventory() -> None:
    skills_root = ROOT / "skills"
    assert (skills_root / "README.md").is_file()
    assert {path.name for path in skills_root.iterdir() if path.is_dir()} == set(SKILLS)
    for name, expected_files in SKILLS.items():
        skill = skills_root / name
        actual_files = {
            path.relative_to(skill).as_posix()
            for path in skill.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        assert actual_files == expected_files


def test_retained_skill_frontmatter_and_python_scripts() -> None:
    for name in SKILLS:
        text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith(f"---\nname: {name}\n")
        assert "description:" in text.split("---", 2)[1]
        for relative in SKILLS[name]:
            if relative.endswith(".py"):
                script = ROOT / "skills" / name / relative
                compile(script.read_text(encoding="utf-8"), str(script), "exec")

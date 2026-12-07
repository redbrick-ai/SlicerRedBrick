set(MODULE_NAME RedBrick)
set(MODULE_PYTHON_SCRIPTS
  ${MODULE_NAME}.py
  RedBrickLib/__init__.py
  RedBrickLib/annotations.py
  RedBrickLib/scene.py
)
slicerMacroBuildScriptedModule(
  NAME ${MODULE_NAME}
  SCRIPTS ${MODULE_PYTHON_SCRIPTS}
)

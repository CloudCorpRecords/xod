async def fill_demo(signed):
    # Use only the public demo instructions on this exact page. Neither the
    # password nor the resulting session is sent to a model.
    values = (await signed.evaluate_js("""(() => {
      if(location.href!=='https://the-internet.herokuapp.com/login' ||
         document.querySelector('form#login').action!=='https://the-internet.herokuapp.com/authenticate')return [];
      return Array.from(document.querySelectorAll('.subheader em'),e=>e.innerText)
    })()""")).get("result")
    assert values and len(values)==2 and all(values), "Demo sign-in unavailable"
    for selector,val in zip(("#username","#password"),values):
        assert (await signed.type_text(selector,val)).get("success")

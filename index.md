---
layout: default
title: "MetaDrive Arena — Multi-Agent Racing Competition Platform"
---
{% include hero.html %}

<!-- TL;DR -->

<div class="container">
<div class="tldr" markdown="1">

### TL;DR

- FastAPI-based evaluation server for multi-agent racing on the [MetaDrive](https://github.com/metadriverse/metadrive) simulator
- Students upload trained agents and compete against all opponents, with live leaderboard and match replays.
- Built for UCLA CS260R (Reinforcement Learning) — Winter 2026 competition completed

</div>

<!-- Demo Video -->

<div id="demo">
<div class="container">
<div class="video-wrapper">
<video controls autoplay muted loop playsinline>
  <source src="https://github.com/user-attachments/assets/87834604-811b-412c-b926-980d6ff8e9ce" type="video/mp4">
  Your browser does not support the video tag.
</video>
</div>
</div>
</div>

<!-- Features -->

<section class="section section-alt" id="features">
<div class="container" markdown="1">

## Features

{% include features.html %}

</div>
</section>



<!-- Maps -->

<section class="section" id="maps">
<div class="container" markdown="1">

## Race Tracks

4 custom-designed maps testing different driving skills
{: .section-subtitle}

{% include maps.html %}

</div>
</section>



<!-- Architecture -->

<section class="section section-alt" id="architecture">
<div class="container" markdown="1">

## Architecture

{: .section-subtitle}

{% include architecture.html %}

</div>
</section>


<!-- Competition Results -->

<section class="section" id="results">
<div class="container">

<h2>Competition Results</h2>
<p class="section-subtitle">CS260R Reinforcement Learning — Winter 2026</p>

<div class="leaderboard-tabs">
  <button class="leaderboard-tab active" onclick="switchLeaderboard('public', this)">Public Round</button>
  <button class="leaderboard-tab" onclick="switchLeaderboard('final', this)">Final Round</button>
</div>

<div class="leaderboard-frame-wrapper">
  <iframe id="leaderboard-iframe" src="https://vail-ucla.github.io/MetaDrive-Arena/26winter/leaderboard_26w_public.html" loading="lazy"></iframe>
</div>

<script>
function switchLeaderboard(round, btn) {
  var urls = {
    public: 'https://vail-ucla.github.io/MetaDrive-Arena/26winter/leaderboard_26w_public.html',
    final: 'https://vail-ucla.github.io/MetaDrive-Arena/26winter/leaderboard_26w_final.html'
  };
  document.getElementById('leaderboard-iframe').src = urls[round];
  document.querySelectorAll('.leaderboard-tab').forEach(function(t) { t.classList.remove('active'); });
  btn.classList.add('active');
}
</script>

</div>
</section>


<!-- Acknowledgments -->

<section class="section">
<div class="container">
<div class="acknowledgments" markdown="1">

## Acknowledgments

Designed and developed by [Matthew Leng](https://github.com/matthew-leng) and [Haoyuan Cai](https://github.com/victorique-de-blois), [VAIL @ UCLA](https://vail-ucla.github.io/).

Built on the [MetaDrive](https://github.com/metadriverse/metadrive) simulator.

</div>
</div>
</section>

<template>
  <section class="page-content p-6">
    <div class="card flex flex-col gap-3 p-4" aria-labelledby="interface-title">
      <h1 id="interface-title" class="page-title">{{ route.meta.title }}</h1>
      <p>Choisissez <strong>React</strong> dans le lanceur Structura, puis ajoutez ce chemin à l’adresse ouverte.</p>
      <label class="flex flex-col gap-1">
        Chemin à reprendre
        <input :value="'#' + route.fullPath" readonly class="input w-full font-mono" @focus="$event.target.select()" />
      </label>
      <RouterLink to="/">Retour à Structura</RouterLink>
    </div>
  </section>
</template>

<script setup>
import { RouterLink, useRoute } from 'vue-router'

const route = useRoute()
</script>
